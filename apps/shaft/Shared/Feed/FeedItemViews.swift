import SHAFTKit
import SwiftUI

// One view per item kind of the contract (§4.4), each with what the HTML feed draws for it (§14). A message with text
// has Copy, Reply (its whole Markdown source), New Thread From Here and Select text in its long-press menu (on the Mac:
// its right-click menu, with ↩ Reply on a selection made in place). Copy, Reply and New Thread From Here also appear
// in the action row on the Mac and in the footers kept in view on iOS. An answer or a message the instance sent has
// its thumbs in the menu too, and always in its footer.

struct FeedItemView: View {
    let item: FeedItem
    let archived: Bool

    var body: some View {
        switch item {
        case .user(let turn): UserItemView(turn: turn)
        case .assistant(let answer): AssistantItemView(answer: answer, archived: archived)
        case .retried(let retried): RetriedView(retried: retried)
        case .sent(let message): SentItemView(message: message)
        case .later(let message): LaterItemView(message: message)
        case .ended(let ended): EndedView(ended: ended, archived: archived)
        case .cleared(let cleared): ClearedView(cleared: cleared)
        case .unknown(_, let type):
            Text("This app does not show “\(type)” items yet: update it.")
                .font(.footnote).foregroundStyle(Color.textSecondary)
        }
    }
}

enum ReactionMenu {
    static let emojis = ["👍", "❤️", "😂", "😮", "🙏", "👎"]
}

/// The long-press menu of a message, with reactions and the actions available for its text.
struct MessageMenu: ViewModifier {
    let source: String
    var rating: Rating?
    var k: Int?
    var file: String?
    var rateable = false
    var cancel: (() -> Void)? = nil
    var key: String? = nil
    var reactionItem: FeedItem? = nil
    @Environment(ChatScreenModel.self) private var screen

    func body(content: Content) -> some View {
        content
            // The Mac's text view draws its own right-click menu from this (it selects in place: no Select text).
            .environment(\.messageMenu, MessageMenuContext(source: source, rating: rating, k: k, file: file,
                                                           rateable: rateable, cancel: cancel, key: key,
                                                           reactionItem: reactionItem))
            .contextMenu {
                if !source.isEmpty {
                    Button { Clipboard.copy(source) } label: { Label("Copy", systemImage: "doc.on.doc") }
                    if !screen.archived {
                        Button {
                            screen.reply(with: source, file: screen.replyIdentity(file: file, k: k))
                        } label: { Label("Reply", systemImage: "arrowshape.turn.up.left") }
                        Button {
                            screen.reply(with: source, file: screen.replyIdentity(file: file, k: k), dictate: true)
                        } label: { Label("Reply by Dictating", systemImage: "mic") }
                    }
                }
                if let key, !screen.archived {
                    Button { screen.fork(key: key) } label: {
                        Label("New Thread From Here", systemImage: "arrow.triangle.branch")
                    }
                }
                if !source.isEmpty, !screen.archived, screen.contextGroup != nil {
                    Button { screen.decide(source) } label: { Label("Confirm as Decision…", systemImage: "checkmark.circle") }
                    if screen.canSaveQuestion {
                        Button { screen.saveQuestion(source) } label: { Label("Save as Open Question…", systemImage: "questionmark.circle") }
                    }
                }
                #if os(iOS)
                if !source.isEmpty {
                    Button { screen.select(RenderedText.plain(source)) } label: {
                        Label("Select text", systemImage: "selection.pin.in.out")
                    }
                }
                #endif
                if let cancel {
                    Button("Cancel", action: cancel)
                }
                if let item = reactionItem, let target = screen.chat.readTarget(for: item) {
                    if screen.chat.isRead(item) {
                        Button("Read", systemImage: "checkmark") {}.disabled(true)
                    } else {
                        Button("Mark as Read") { screen.chat.markRead(target) }
                    }
                }
                if let item = reactionItem, screen.chat.canReact(to: item) {
                    let current = item.reactions.first(where: { $0.by == "operator" })?.emoji
                    Menu("React", systemImage: "face.smiling") {
                        ForEach(ReactionMenu.emojis, id: \.self) { emoji in
                            Button { screen.react(item, emoji: emoji) } label: {
                                if emoji == current {
                                    Label(emoji, systemImage: "checkmark")
                                } else {
                                    Text(emoji)
                                }
                            }
                        }
                    }
                    if current != nil {
                        Button("Remove Reaction") { screen.react(item, emoji: "") }
                    }
                }
                if rateable {
                    Divider()
                    Button { screen.thumb("up", k: k, file: file, current: rating) } label: {
                        Label(rating?.thumb == "up" ? "Remove thumbs up" : "Thumbs up",
                              systemImage: rating?.thumb == "up" ? "hand.thumbsup.fill" : "hand.thumbsup")
                    }
                    Button { screen.thumb("down", k: k, file: file, current: rating) } label: {
                        Label(rating?.thumb == "down" ? "Remove thumbs down" : "Thumbs down",
                              systemImage: rating?.thumb == "down" ? "hand.thumbsdown.fill" : "hand.thumbsdown")
                    }
                }
            }
    }
}

extension View {
    /// A long press lifts text on an opaque surface; cycle cards keep their tint in the preview too.
    func liftsOnCanvas(tint: Color = .clear) -> some View {
        #if os(iOS)
        padding(Design.Space.s8)
            .background {
                Color.canvas.overlay(tint)
                    .clipShape(.rect(cornerRadius: Design.Radius.card, style: .continuous))
            }
            .contentShape(.contextMenuPreview, .rect(cornerRadius: Design.Radius.card, style: .continuous))
            .padding(-Design.Space.s8)
        #else
        self
        #endif
    }

    func messageMenu(_ source: String, rating: Rating? = nil, k: Int? = nil, file: String? = nil,
                     rateable: Bool = false, cancel: (() -> Void)? = nil, key: String? = nil,
                     reactionItem: FeedItem? = nil) -> some View {
        modifier(MessageMenu(source: source, rating: rating, k: k, file: file, rateable: rateable,
                             cancel: cancel, key: key, reactionItem: reactionItem))
    }
}

private struct ReactionPills: View {
    let item: FeedItem
    @Environment(ChatScreenModel.self) private var screen

    var body: some View {
        if !item.reactions.isEmpty {
            HStack(spacing: Design.Space.s4) {
                ForEach(item.reactions, id: \.by) { reaction in
                    let own = reaction.by == "operator"
                    let label = own ? String(localized: "You reacted \(reaction.emoji)") :
                        String(localized: "\(screen.instance) reacted \(reaction.emoji)")
                    let pill = Text(reaction.emoji)
                        .font(Design.Text.pill)
                        .padding(.horizontal, Design.Space.s8)
                        .padding(.vertical, Design.Space.s4)
                        .background(own ? Color.brand.opacity(0.18) : Color.primary.opacity(0.07), in: Capsule())
                    if own && screen.chat.canReact(to: item) {
                        Button { screen.react(item, emoji: "") } label: { pill }
                            .buttonStyle(.plain)
                            .accessibilityLabel(label)
                            .accessibilityHint("Removes your reaction")
                    } else {
                        pill.accessibilityLabel(label)
                    }
                }
            }
        }
    }
}

// MARK: - The operator's messages

struct UserItemView: View {
    let turn: UserItem
    @Environment(ChatScreenModel.self) private var screen
    #if os(macOS)
    @Environment(\.openWindow) private var openWindow
    #endif
    @State private var hovering = false
    private var spoken: Bool { turn.via == "voice" }

    var body: some View {
        ChipColumn {
            VStack(alignment: .trailing, spacing: Design.Space.s4) {
                VStack(alignment: .leading, spacing: Design.Space.inTurn) {
                    if let looking = turn.looking {
                        ForEach(Array(looking.contexts.enumerated()), id: \.offset) { _, context in
                            Label(context.turnLabel, systemImage: "rectangle.on.rectangle")
                                .font(Design.Text.metadata).foregroundStyle(Color.textSecondary)
                        }
                    }
                    if let page = turn.page {
                        Button {
                            #if os(macOS)
                            screen.openClickedTarget(ArtifactTarget.of(page.slug), using: openWindow)
                            #else
                            screen.openArtifact(page.slug)
                            #endif
                        } label: {
                            Label {
                                Text("Written by the page “\(page.title)”", tableName: "PageMessage")
                            } icon: {
                                Image(systemName: "doc.richtext")
                            }
                            .font(Design.Text.metadata).foregroundStyle(Color.textSecondary)
                        }
                        .buttonStyle(.plain)
                    }
                    if !turn.text.isEmpty { MessageOperatorText(text: turn.text) }
                    AttachmentsView(attachments: turn.attachments, instance: screen.instance, ts: turn.ts, message: turn.key)
                    ChipRow(edits: turn.edits, deleted: turn.deleted, comments: turn.comments, feedback: turn.feedback)
                }
                .operatorChip()
                .messageMenu(turn.text, key: turn.key, reactionItem: .user(turn))
                ReactionPills(item: .user(turn))
                HStack(spacing: Design.Space.s4) {
                    #if os(macOS)
                    if !turn.text.isEmpty { HoverActions(source: turn.text, shown: hovering, key: turn.key).padding(.trailing, 6) }
                    #endif
                    // Said aloud in voice mode (`via: voice`): its text is the transcript, which may hold
                    // recognition errors.
                    if spoken { Image(systemName: "waveform").imageScale(.small) }
                    Text(Stamp.time(turn.ts))
                    if turn.interjected { Text("· during its reply") }
                }
                .font(Design.Text.metadata)
                .foregroundStyle(Color.textSecondary)
                .accessibilityLabel((spoken ? "Spoken, " : "") + (turn.interjected ? "sent \(Stamp.full(turn.ts)), during its reply"
                                                                                  : "sent \(Stamp.full(turn.ts))"))
            }
        }
        #if os(macOS)
        .onHover { hovering = $0 }
        #endif
        .accessibilityElement(children: .contain)
        .accessibilityLabel("You")
    }
}

/// A message of the operator's: trailing, at most 78% of the column (spec §3), whatever it holds.
struct ChipColumn: Layout {
    private let share = 0.78

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let size = subviews.first?.sizeThatFits(ProposedViewSize(width: proposal.width.map { $0 * share }, height: nil))
            ?? .zero
        return CGSize(width: proposal.width ?? size.width, height: size.height)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        guard let view = subviews.first else { return }
        let width = view.sizeThatFits(ProposedViewSize(width: bounds.width * share, height: nil)).width
        view.place(at: CGPoint(x: bounds.maxX, y: bounds.minY), anchor: .topTrailing,
                   proposal: ProposedViewSize(width: min(width, bounds.width * share), height: nil))
    }
}

extension View {
    /// The operator's own message: `operator` fill, radius 18, the composer's text insets.
    func operatorChip() -> some View {
        padding(.horizontal, Design.Space.s12)
            .padding(.vertical, 9)
            .background(Color.operatorChip, in: RoundedRectangle(cornerRadius: Design.Radius.chip, style: .continuous))
    }

    /// The same chip at reduced emphasis, for what has not reached the instance yet (next cycle, queued).
    func waitingChip() -> some View {
        padding(.horizontal, Design.Space.s12)
            .padding(.vertical, 9)
            .background(Color.canvas, in: RoundedRectangle(cornerRadius: Design.Radius.chip, style: .continuous))
            .overlay {
                RoundedRectangle(cornerRadius: Design.Radius.chip, style: .continuous).strokeBorder(Color.hairline)
            }
    }
}

/// "✎ edited <path>", "🗑 deleted <path>", "💬 c3", "👎 feedback": what went with an operator's message.
struct ChipRow: View {
    var edits: [String] = []
    var deleted: [String] = []
    var comments: [CommentRef] = []
    var feedback: [String] = []
    @Environment(ChatScreenModel.self) private var screen
    #if os(macOS)
    @Environment(\.openWindow) private var openWindow
    #endif

    var body: some View {
        if !(edits.isEmpty && deleted.isEmpty && comments.isEmpty && feedback.isEmpty) {
            FlowLayout {
                ForEach(edits, id: \.self) { path in
                    Button {
                        #if os(macOS)
                        screen.openClickedTarget(path, using: openWindow)
                        #else
                        screen.openDocument(path)
                        #endif
                    } label: { Chip(symbol: "pencil", text: "edited \(path)") }
                        .buttonStyle(.plain)
                }
                ForEach(deleted, id: \.self) { path in
                    Chip(symbol: "trash", text: "deleted \(path)")
                }
                ForEach(comments, id: \.id) { ref in
                    Button {
                        screen.openLinked(ref.doc, thread: ref.id)
                    } label: { Chip(symbol: "text.bubble", text: ref.id) }
                        .buttonStyle(.plain)
                        .accessibilityLabel("Comment \(ref.id) on \(ref.doc)")
                }
                if !feedback.isEmpty { Chip(symbol: "hand.thumbsdown", text: "feedback") }
            }
        }
    }
}

struct Chip: View {
    let symbol: String
    let text: String

    var body: some View {
        Label(text, systemImage: symbol)
            .font(Design.Text.pill)
            .foregroundStyle(Color.textSecondary)
            .lineLimit(1)
            .padding(.horizontal, Design.Space.s8)
            .padding(.vertical, Design.Space.s4)
            .pill()
            .overlay {          // `elevated` is a hair from `operator`: the line keeps the chip a chip inside a message
                RoundedRectangle(cornerRadius: Design.Radius.pill, style: .continuous).strokeBorder(Color.hairline)
            }
            .quietHitArea()
    }
}

// MARK: - The instance's answers

struct AssistantItemView: View {
    let answer: AssistantItem
    let archived: Bool
    @Environment(ChatScreenModel.self) private var screen
    #if os(macOS)
    @Environment(\.openWindow) private var openWindow
    #endif
    @Environment(InstancesStore.self) private var store
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var hovering = false
    @State private var steps = false
    @State private var timed = false

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.inTurn) {
            if !answer.content.isEmpty {
                // A reply cut short ends mid-text: what it left open is closed, as while it streamed.
                let finished = !answer.incomplete && answer.failure == nil
                let display = finished ? MailLinks.split(answer.content)
                    : (text: PartialMarkdown.closed(answer.content), boxes: [])
                MailReplyContent(display: display, instance: screen.instance, client: store.client) {
                    MessageMarkdown(source: display.text).liftsOnCanvas()
                }
                .messageMenu(answer.content, rating: answer.rating, k: answer.k,
                             rateable: answer.failure == nil, key: answer.key, reactionItem: .assistant(answer))
            } else if answer.failure == nil {
                Text("(no answer)").foregroundStyle(Color.textSecondary).italic()
                    .messageMenu("", reactionItem: .assistant(answer))
            }
            if answer.incomplete {
                Label("incomplete", systemImage: "exclamationmark.circle").font(.caption).foregroundStyle(Color.warning)
            }
            if let failure = answer.failure {
                FailureView(failure: failure)
                    .messageMenu("", reactionItem: answer.content.isEmpty ? .assistant(answer) : nil)
            }
            ForEach(answer.docs, id: \.path) { doc in
                Button {
                    #if os(macOS)
                    screen.openClickedTarget(doc.path, using: openWindow)
                    #else
                    screen.openDocument(doc.path)
                    #endif
                } label: {
                    DocCard(path: doc.path, created: doc.created, archived: archived)
                }
                .buttonStyle(.plain)
            }
            ForEach(answer.artifacts, id: \.slug) { artifact in
                Button {
                    #if os(macOS)
                    screen.openClickedTarget(ArtifactTarget.of(artifact.slug), using: openWindow)
                    #else
                    screen.openArtifact(artifact.slug)
                    #endif
                } label: {
                    ArtifactCard(title: artifact.title, created: artifact.created, archived: archived)
                }
                .buttonStyle(.plain)
            }
            ForEach(answer.maps) { map in
                MapCard(map: map, instance: screen.instance)
            }
            if !answer.attachments.isEmpty {
                AttachmentsView(attachments: answer.attachments, instance: screen.instance, ts: answer.ts, message: answer.key)
            }
            if !answer.answered.isEmpty || !answer.opened.isEmpty {
                FlowLayout {
                    ForEach(answer.answered, id: \.id) { ref in
                        Button {
                            screen.openLinked(ref.doc, thread: ref.id)
                        } label: {
                            Chip(symbol: "text.bubble", text: "answered \(ref.id)")
                        }
                        .buttonStyle(.plain)
                    }
                    ForEach(answer.opened, id: \.id) { ref in
                        Button {
                            screen.openLinked(ref.doc, thread: ref.id)
                        } label: {
                            Chip(symbol: "text.bubble", text: "opened \(ref.id)")
                        }
                        .buttonStyle(.plain)
                    }
                }
            }
            if let model = answer.model {
                let name = [model.name, model.effort].compactMap { $0 }.joined(separator: " · ")
                Text(model.fallback.map { String(localized: "\(model.name) was not available: answered by \($0)") }
                     ?? String(localized: "Answered by \(name)"))
                    .font(Design.Text.metadata).foregroundStyle(Color.textSecondary)
            }
            if let spoken = answer.spoken {
                HStack(spacing: Design.Space.s4) {
                    Label(spoken.line, systemImage: "waveform")
                        .font(Design.Text.metadata).foregroundStyle(Color.textSecondary)
                    if let unheard = answer.unheard {
                        ReadAloudButton(id: screen.readAloudID(answer.key) + "-rest", source: unheard,
                                        readLabel: "Read the rest aloud")
                    }
                }
            }
            AnswerFooter(id: screen.readAloudID(answer.key), ts: answer.ts, source: answer.content,
                         rating: answer.rating, k: answer.k, file: nil,
                         keepActions: answer.last, key: answer.key, hovering: hovering,
                         steps: answer.activity.count, stepsOpen: $steps,
                         timing: answer.timing, timingOpen: $timed,
                         rateable: !answer.content.isEmpty && answer.failure == nil, reactionItem: .assistant(answer))
            if timed, let timing = answer.timing, !timing.lines.isEmpty {
                ActivityList(activity: timing.lines).transition(.opacity)
            }
            #if os(iOS)
            // The iPhone's footer has no room for a second pill: the time breakdown opens with the steps, first.
            if steps, let timing = answer.timing, !timing.lines.isEmpty {
                ActivityList(activity: ["⏱ \(timing.whole)"] + timing.lines).transition(.opacity)
            }
            #endif
            if steps && !answer.activity.isEmpty {
                ActivityList(activity: answer.activity).transition(.opacity)
            }
        }
        .motion(Design.Motion.spring, value: steps, reduce: reduceMotion)
        .motion(Design.Motion.spring, value: timed, reduce: reduceMotion)
        .frame(maxWidth: .infinity, alignment: .leading)
        #if os(macOS)
        .onHover { hovering = $0 }
        #endif
        .accessibilityElement(children: .contain)
        .accessibilityLabel("\(screen.instance)")
    }
}

/// Reactions sit above the 28 pt action row with the time, steps and thumbs.
/// Read aloud is available on every nonempty instance message. On iOS Copy, Reply and New Thread From Here stand before
/// the thumbs on the last answer, kept in view. On the Mac they follow the thumbs on
/// every message, the last one too, while the pointer is over it, as the web does on a computer. It wraps rather than
/// overlap at the largest text sizes.
struct AnswerFooter: View {
    let id: String
    let ts: Date
    let source: String
    let rating: Rating?
    let k: Int?
    let file: String?
    let keepActions: Bool
    var key: String? = nil
    var hovering = false
    /// How many steps the answer took, and their list being open below this row.
    var steps = 0
    var stepsOpen: Binding<Bool> = .constant(false)
    /// Where the reply's time went ("⏱ 2m 01s"), and its lines being open below this row: a pill of its own on the Mac;
    /// on iOS its lines open with the steps.
    var timing: ReplyTiming? = nil
    var timingOpen: Binding<Bool> = .constant(false)
    /// A question not answered yet: Reply stands out in `accent`, at the end of the row.
    var asksReply = false
    /// A turn with no answer text, a failure and nothing else, has nothing to rate.
    var rateable = true
    var reactionItem: FeedItem? = nil
    @Environment(ChatScreenModel.self) private var screen

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            if let reactionItem { ReactionPills(item: reactionItem) }
            actionRow
        }
    }

    private var actionRow: some View {
        let replyTo = screen.replyIdentity(file: file, k: k)
        return HStack(spacing: Design.Space.s8) {
            FlowLayout(spacing: 0) {
                Text(Stamp.time(ts))
                    .font(Design.Text.metadata)
                    .foregroundStyle(Color.textTertiary)
                    .accessibilityLabel(Stamp.full(ts))
                    .padding(.trailing, Design.Space.s8)
                    .overlay(alignment: .trailing) {
                        if let item = reactionItem, screen.chat.isRead(item) {
                            Image(systemName: "checkmark")
                                .font(.system(size: 7))
                                .foregroundStyle(Color.textTertiary)
                                .accessibilityLabel("Read")
                        }
                    }
                if steps > 0 {
                    StepsPill(count: steps, open: stepsOpen).padding(.trailing, Design.Space.s4)
                }
                #if os(macOS)
                if let timing, !timing.lines.isEmpty {
                    TimingPill(whole: timing.whole, open: timingOpen).padding(.trailing, Design.Space.s4)
                }
                #endif
                #if os(iOS)
                if keepActions && !source.isEmpty {
                    CopyButton(text: source)
                    if !screen.archived && !asksReply { ReplyIcon(source: source, file: replyTo) }
                    if let key, !screen.archived { ForkIcon(key: key) }
                }
                if !source.isEmpty { ReadAloudButton(id: id, source: source) }
                #endif
                if rateable {
                    // Always here, on every message and answer: never only on hover or in a menu (2026-11-04).
                    ThumbButton(thumb: "up", rating: rating) { screen.thumb("up", k: k, file: file, current: rating) }
                    ThumbButton(thumb: "down", rating: rating) {
                        screen.thumb("down", k: k, file: file, current: rating)
                    }
                    if let rating {
                        RatingState(rating: rating) { screen.sendRating(rating, k: k, file: file) }
                            .padding(.leading, Design.Space.s4)
                    }
                }
                #if os(macOS)
                // After the thumbs: hidden, they keep their room, which must not open a gap before the thumbs.
                if !source.isEmpty { HoverActions(source: source, file: replyTo, shown: hovering, key: key, reply: !asksReply,
                                                         readAloud: true, id: id) }
                #endif
            }
            Spacer(minLength: 0)
            if asksReply && (!source.isEmpty || file != nil) && !screen.archived {
                HStack(spacing: Design.Space.s8) {
                    Button { screen.reply(with: source.isEmpty ? "(a file)" : source, file: file) } label: {
                        Label("Reply", systemImage: "arrowshape.turn.up.left")
                            .font(Design.Text.pill)
                            .foregroundStyle(Color.brand)
                            .frame(minHeight: Design.Space.s24 + Design.Space.s4)
                            .quietHitArea()
                    }
                    Button { screen.reply(with: source.isEmpty ? "(a file)" : source, file: file, dictate: true) } label: {
                        Image(systemName: "mic")
                            .font(Design.Text.pill)
                            .foregroundStyle(Color.brand)
                            .frame(minHeight: Design.Space.s24 + Design.Space.s4)
                            .quietHitArea()
                    }
                    .help("Reply by dictating")
                    .accessibilityLabel("Reply by dictating")
                }
                .buttonStyle(.plain)
                .fixedSize()
                .layoutPriority(1)
            }
        }
    }
}

/// Reply for a whole message.
private struct ReplyIcon: View {
    let source: String
    var file: String? = nil
    @Environment(ChatScreenModel.self) private var screen

    var body: some View {
        HStack(spacing: 0) {
            Button { screen.reply(with: source, file: file) } label: { QuietIcon(symbol: "arrowshape.turn.up.left") }
                .buttonStyle(.plain)
                .help("Reply")
                .accessibilityLabel("Reply")
            Button { screen.reply(with: source, file: file, dictate: true) } label: { QuietIcon(symbol: "mic") }
                .buttonStyle(.plain)
                .help("Reply by dictating")
                .accessibilityLabel("Reply by dictating")
        }
    }
}

/// Start a new thread from a message.
private struct ForkIcon: View {
    let key: String
    @Environment(ChatScreenModel.self) private var screen

    var body: some View {
        Button { screen.fork(key: key) } label: { QuietIcon(symbol: "arrow.triangle.branch") }
            .buttonStyle(.plain)
            .help("New Thread From Here")
            .accessibilityLabel("New Thread From Here")
    }
}

#if os(macOS)
/// Copy, Reply and New Thread From Here for a whole message, after the thumbs while the pointer is over it
/// (the web on a computer). Always laid out, so the feed does not move as the pointer passes.
struct HoverActions: View {
    let source: String
    var file: String? = nil
    let shown: Bool
    var key: String? = nil
    /// False where the footer's own Reply stands at the row's end (a question).
    var reply = true
    var readAloud = false
    var id = ""
    @Environment(ChatScreenModel.self) private var screen

    var body: some View {
        HStack(spacing: 0) {
            Group {
                CopyButton(text: source).help("Copy")
                if reply && !screen.archived { ReplyIcon(source: source, file: file) }
                if let key, !screen.archived { ForkIcon(key: key) }
            }
            .opacity(shown ? 1 : 0)
            .allowsHitTesting(shown)
            if readAloud {
                ReadAloudButton(id: id, source: source)
                    .opacity(shown || ReadAloudRequests.shared.isActive(id) ? 1 : 0)
                    .allowsHitTesting(shown || ReadAloudRequests.shared.isActive(id))
            }
        }
    }
}
#endif

struct ThumbButton: View {
    let thumb: String
    let rating: Rating?
    let action: () -> Void

    private var displayedReason: String? {
        guard let rating, rating.thumb == thumb else { return nil }
        if rating.isAboutDelivery { return RatingCopy.notNeeded }
        return rating.reason.isEmpty ? nil : rating.reason
    }

    var body: some View {
        let lit = rating?.thumb == thumb
        let fallback = thumb == "up" ? String(localized: "Thumbs up") : String(localized: "Thumbs down")
        let value: LocalizedStringKey = if lit, let displayedReason {
            "On: \(displayedReason)"
        } else if lit {
            "On"
        } else {
            "Off"
        }
        Button(action: action) {
            QuietIcon(symbol: "hand.thumbs\(thumb)\(lit ? ".fill" : "")", colour: lit ? .brand : .textTertiary)
        }
        .buttonStyle(.plain)
        .help(displayedReason ?? fallback)
        .accessibilityLabel(thumb == "up" ? "Thumbs up" : "Thumbs down")
        .accessibilityValue(value)
        .accessibilityHint(lit ? "Removes the rating" : "")
    }
}

/// "sent 14:06", "waiting for your next message", or Send… for a rating kept and not sent.
struct RatingState: View {
    let rating: Rating
    let send: () -> Void

    var body: some View {
        if let sent = rating.sent {
            Text("sent \(Stamp.time(sent.ts))").font(Design.Text.metadata).foregroundStyle(Color.textTertiary)
        } else if rating.pending {
            Text("goes with your next message").font(Design.Text.metadata).foregroundStyle(Color.textTertiary)
        } else {
            Button(action: send) {
                Text(rating.isAboutDelivery ? "Send" : "Send…")
                    .font(Design.Text.pill).foregroundStyle(Color.brand).quietHitArea()
            }
            .buttonStyle(.plain)
            .accessibilityHint("Sends this rating to the instance")
        }
    }
}

/// "⚙ 4 steps" beside an answer's time: opens what it did below the row.
struct StepsPill: View {
    let count: Int
    @Binding var open: Bool

    var body: some View {
        Button { open.toggle() } label: {
            HStack(spacing: Design.Space.s4) {
                Image(systemName: "gearshape").accessibilityHidden(true)
                Text(count == 1 ? "1 step" : "\(count) steps")
            }
            .font(Design.Text.pill)
            .foregroundStyle(Color.textTertiary)
            .padding(.horizontal, Design.Space.s8)
            .padding(.vertical, Design.Space.s4)
            .pill()
            .quietHitArea()
        }
        .buttonStyle(.plain)
        .accessibilityLabel("What it did, \(count) steps")
        .accessibilityValue(open ? "Shown" : "Hidden")
        .accessibilityHint(open ? "Hides every step" : "Shows every step")
    }
}

/// "⏱ 2m 01s" beside an answer's time: opens where the reply's time went below the row.
struct TimingPill: View {
    let whole: String
    @Binding var open: Bool

    var body: some View {
        Button { open.toggle() } label: {
            HStack(spacing: Design.Space.s4) {
                Image(systemName: "stopwatch").accessibilityHidden(true)
                Text(whole)
            }
            .font(Design.Text.pill)
            .foregroundStyle(Color.textTertiary)
            .padding(.horizontal, Design.Space.s8)
            .padding(.vertical, Design.Space.s4)
            .pill()
            .quietHitArea()
        }
        .buttonStyle(.plain)
        .accessibilityLabel("Reply time, \(whole)")
        .accessibilityValue(open ? "Shown" : "Hidden")
        .accessibilityHint(open ? "Hides where the time went" : "Shows where the time went")
    }
}

/// What a reply did, step by step.
struct ActivityList: View {
    let activity: [String]

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            ForEach(Array(activity.enumerated()), id: \.offset) { _, line in
                Text(line).font(.caption.monospaced()).foregroundStyle(Color.textSecondary)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
    }
}

/// A small text that opens what it holds below it: a block's detail, kept out of the reading.
struct QuietDisclosure<Content: View>: View {
    let title: LocalizedStringKey
    @ViewBuilder var content: () -> Content
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var open = false

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            Button { open.toggle() } label: {
                HStack(spacing: Design.Space.s4) {
                    Text(title)
                    Image(systemName: "chevron.right")
                        .imageScale(.small)
                        .rotationEffect(.degrees(open ? 90 : 0))
                        .accessibilityHidden(true)
                }
                .font(.caption)
                .foregroundStyle(Color.textSecondary)
                .quietHitArea()
            }
            .buttonStyle(.plain)
            #if os(macOS)
            .padding(.vertical, -Design.Footer.slack)      // the Mac's 28 pt target takes no layout: a bar stops at the text
            #endif
            .accessibilityValue(open ? "Shown" : "Hidden")
            if open { content().transition(.opacity) }
        }
        .motion(Design.Motion.spring, value: open, reduce: reduceMotion)
    }
}

/// A document an answer made or changed: opens it. In an earlier chat it opens the current file.
struct DocCard: View {
    let path: String
    let created: Bool
    let archived: Bool

    var body: some View {
        HStack(spacing: Design.Space.s12) {
            Image(systemName: "doc.richtext").foregroundStyle(Color.brand).accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 2) {
                HStack(alignment: .firstTextBaseline, spacing: Design.Space.s8) {
                    Text(path).lineLimit(1).truncationMode(.middle)
                    if !archived {
                        Text(created ? "created" : "changed")
                            .font(.caption)
                            .foregroundStyle(Color.textSecondary)
                            .fixedSize()
                    }
                }
                if archived {
                    Text("Open in the current chat to edit or comment")
                        .font(.caption).foregroundStyle(Color.textSecondary)
                }
            }
            Spacer(minLength: 0)
            Image(systemName: "chevron.right").font(.caption).foregroundStyle(Color.textTertiary)
                .accessibilityHidden(true)
        }
        .padding(.horizontal, Design.Space.s12)
        .frame(minHeight: Design.Space.s24 + Design.Space.s20)
        .elevatedBlock()
        .contentShape(.rect(cornerRadius: Design.Radius.card, style: .continuous))
        .accessibilityElement(children: .combine)
        .accessibilityHint("Opens the document")
    }
}

/// An artifact an answer made or changed: opens it in the side panel (its current version, also from an earlier chat).
struct ArtifactCard: View {
    let title: String
    let created: Bool
    let archived: Bool

    var body: some View {
        HStack(spacing: Design.Space.s12) {
            Image(systemName: "chart.bar.doc.horizontal").foregroundStyle(Color.brand).accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 2) {
                HStack(alignment: .firstTextBaseline, spacing: Design.Space.s8) {
                    Text(title).lineLimit(1).truncationMode(.tail)
                    Text(created ? "artifact created" : "artifact changed")
                        .font(.caption)
                        .foregroundStyle(Color.textSecondary)
                        .fixedSize()
                }
                if archived {
                    Text("Opens its current version")
                        .font(.caption).foregroundStyle(Color.textSecondary)
                }
            }
            Spacer(minLength: 0)
            Image(systemName: "chevron.right").font(.caption).foregroundStyle(Color.textTertiary)
                .accessibilityHidden(true)
        }
        .padding(.horizontal, Design.Space.s12)
        .frame(minHeight: Design.Space.s24 + Design.Space.s20)
        .elevatedBlock()
        .contentShape(.rect(cornerRadius: Design.Radius.card, style: .continuous))
        .accessibilityElement(children: .combine)
        .accessibilityHint("Opens the artifact")
    }
}

/// Why a reply failed and what to do (§4.4 `failure`): Retry (asking first when it must), the pages to check, and
/// the raw note under Technical details.
struct FailureView: View {
    let failure: Failure
    @Environment(ChatScreenModel.self) private var screen
    @Environment(InstancesStore.self) private var store
    @Environment(\.openURL) private var openURL
    @State private var details = false

    private var stopped: Bool { failure.kind == "stopped" }

    var body: some View {
        BarBlock(colour: stopped ? .hairline : .danger) {
            VStack(alignment: .leading, spacing: Design.Space.s4) {
                Text(failure.why)
                    .foregroundStyle(stopped ? Color.textSecondary : Color.textPrimary)
                    .fixedSize(horizontal: false, vertical: true)
                if let action = failure.action {
                    Text(action).font(.subheadline).foregroundStyle(Color.textSecondary)
                }
                if failure.retry != nil || !failure.links.isEmpty {
                    FlowLayout(spacing: Design.Space.s12) {
                        if let retry = failure.retry {
                            Button("Retry") { screen.retry(retry) }
                                .buttonStyle(CompactAccentButton())
                        }
                        ForEach(failure.links, id: \.url) { link in
                            Button {
                                if let url = store.client.credential.webURL(link.url) { openURL(url) }
                            } label: {
                                Text(link.label).font(Design.Text.pill).foregroundStyle(Color.brand).quietHitArea()
                            }
                            .buttonStyle(.plain)
                            .accessibilityHint("Opens the web page")
                        }
                    }
                    .padding(.top, Design.Space.s4)
                }
                if !failure.detail.isEmpty {
                    QuietDisclosure(title: "Technical details") {
                        Text(failure.detail)
                            .font(.caption.monospaced())
                            .foregroundStyle(Color.textSecondary)
                            .textSelection(.enabled)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                }
            }
        }
    }
}

/// A block on a 3 pt bar at its left: what needs the operator or what failed (spec §3).
struct BarBlock<Content: View>: View {
    var colour: Color = .brand
    @ViewBuilder var content: () -> Content

    var body: some View {
        content()
            .padding(.leading, Design.Space.s12)
            .frame(maxWidth: .infinity, alignment: .leading)
            .overlay(alignment: .leading) { AccentBar(color: colour).clipShape(.capsule) }
    }
}

/// A small filled button in `accent`, for the one action a block offers.
struct CompactAccentButton: ButtonStyle {
    @Environment(\.isEnabled) private var enabled

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(Design.Text.pill)
            .foregroundStyle(enabled ? Color.onAccent : Color.textTertiary)
            .padding(.horizontal, Design.Space.s12)
            .padding(.vertical, 5)
            .background(enabled ? Color.brand.opacity(configuration.isPressed ? 0.75 : 1) : Color.hairline,
                        in: RoundedRectangle(cornerRadius: Design.Radius.pill, style: .continuous))
            .quietHitArea()
    }
}

struct RetriedView: View {
    let retried: RetriedItem

    var body: some View {
        Label("The first try failed and was sent again (\(Stamp.time(retried.ts))).",
              systemImage: "arrow.clockwise")
            .font(.footnote)
            .foregroundStyle(Color.textSecondary)
            .frame(maxWidth: .infinity, alignment: .leading)
    }
}

// MARK: - Messages the instance sent, Next-cycle messages, the end

struct SentItemView: View {
    let message: SentItem
    @Environment(ChatScreenModel.self) private var screen
    @Environment(InstancesStore.self) private var store
    @State private var hovering = false

    var heading: String {
        if message.kind == "question" {
            return message.read ? "\(screen.instance) asked you a question (answered)" : "\(screen.instance) asks you"
        }
        return "\(screen.instance) sent you a message"
    }

    /// A question still waiting for its answer: the loudest thing in the feed.
    private var asking: Bool { message.kind == "question" && !message.read }

    /// An open request to write on a PDF opens it from its own button: opened from the list of files, the marks would go
    /// back as an ordinary message and leave the request waiting.
    private var opensFromCard: Bool {
        #if os(iOS)
        message.fileRequest?.kind == "marks" && message.fileRequest?.state == "pending" && message.open
        #else
        false
        #endif
    }

    /// The heading, and beside it where the message came from: "⏾ from its cycle" for a cycle's answer to work left in
    /// this thread; in From, "re: «title»" for the ended thread it answers, which opens that earlier chat.
    @ViewBuilder private var header: some View {
        let title = Text(heading)
            .font(Design.Text.pill)
            .foregroundStyle(asking ? Color.brand : Color.textSecondary)
        if message.fromCycle || message.re != nil {
            FlowLayout(spacing: Design.Space.s8) {
                title
                if message.fromCycle {
                    Label("from its cycle", systemImage: "moon")
                        .font(Design.Text.metadata)
                        .foregroundStyle(Color.textSecondary)
                        .help("Written later, in its cycle, for what was left in this thread")
                }
                if let re = message.re { link(re) }
            }
        } else {
            title
        }
    }

    @ViewBuilder private func link(_ re: ThreadLink) -> some View {
        let label = Text("re: «\(re.title)»").font(Design.Text.pill).lineLimit(1)
        if let open = screen.openEarlier {
            Button { open(re.cid) } label: {
                label.foregroundStyle(Color.brand).quietHitArea()
            }
            .buttonStyle(.plain)
            .help("It answers this archived thread")
            .accessibilityHint("Opens that earlier chat")
        } else {
            label.foregroundStyle(Color.textSecondary)
        }
    }

    private var activeDraft: MessageDraft? {
        guard message.open, message.answer == nil, let draft = message.draft,
              let file = message.file, let choices = message.choices, choices.options.count >= 2,
              screen.chat.questionAnswers.pending[file]?.answer == nil else { return nil }
        return draft
    }

    private var activeMailDraft: MailDraft? {
        guard message.open, message.answer == nil, let draft = message.mailDraft, draft.state == "pending",
              let file = message.file, let choices = message.choices, choices.options.count == 2,
              screen.chat.questionAnswers.pending[file]?.answer == nil else { return nil }
        return draft
    }

    private func mailSource(_ mail: MailEdit) -> String {
        var lines = ["To: \(mail.to)"]
        if !mail.cc.isEmpty { lines.append("Cc: \(mail.cc)") }
        if !mail.bcc.isEmpty { lines.append("Bcc: \(mail.bcc)") }
        lines += ["Subject: \(mail.subject)", "", mail.text]
        return lines.joined(separator: "\n")
    }

    var body: some View {
        let draft = activeDraft
        let mail = activeMailDraft
        let sentMail = message.mailDraft.flatMap { $0.state == "sent" ? $0 : nil }
        let docSource = message.docEdit.map { [$0.title, $0.note].filter { !$0.isEmpty }.joined(separator: "\n") }
        let fileSource = message.fileRequest.map { FileRequestCard.copyText($0, fallback: message.text) }
        let source = docSource ?? fileSource ?? mail.map { draft in
                mailSource(message.file.flatMap { screen.chat.questionAnswers.mailEdits[$0] } ?? MailEdit(from: draft))
            }
            ?? sentMail.map { mailSource(MailEdit(from: $0)) }
            ?? draft.map { draft in
                message.file.flatMap { screen.chat.questionAnswers.edits[$0] } ?? draft.text
            } ?? message.text
        VStack(alignment: .leading, spacing: Design.Space.inTurn) {
            if let doc = message.docEdit {
                header.messageMenu(source, rating: message.rating, file: message.file, rateable: true,
                                   key: message.key, reactionItem: .sent(message))
                DocEditCard(edit: doc, file: message.file, choices: message.choices,
                            open: message.open && message.answer == nil)
            } else if let request = message.fileRequest {
                header.messageMenu(source, rating: message.rating, file: message.file, rateable: true,
                                   key: message.key, reactionItem: .sent(message))
                FileRequestCard(request: request, file: message.file, attachments: message.attachments,
                                fallbackText: message.text, open: message.open && message.answer == nil)
            } else if let mail, let file = message.file, let choices = message.choices {
                header.messageMenu(source, rating: message.rating, file: file, rateable: true,
                                   key: message.key, reactionItem: .sent(message))
                MailDraftCard(draft: mail, file: file, choices: choices)
            } else if let draft, let file = message.file, let choices = message.choices {
                // The menu stays off the card: a long press in its field selects text.
                header.messageMenu(source, rating: message.rating, file: file, rateable: true,
                                   key: message.key, reactionItem: .sent(message))
                DraftCard(draft: draft, file: file, choices: choices)
            } else if sentMail != nil {
                header
                Text(verbatim: source)
                    .font(.body).foregroundStyle(Color.textPrimary)
                    .textSelection(.enabled)
                    .messageMenu(source, rating: message.rating, file: message.file, rateable: true,
                                 key: message.key, reactionItem: .sent(message))
            } else if message.text.isEmpty {
                header.messageMenu("", reactionItem: .sent(message))
            } else {
                header
                let display = MailLinks.split(message.text)
                MailReplyContent(display: display, instance: screen.instance, client: store.client) {
                    MessageMarkdown(source: display.text).liftsOnCanvas(tint: Color.brand.opacity(0.06))
                }
                .messageMenu(message.text, rating: message.rating, file: message.file, rateable: true,
                             key: message.key, reactionItem: .sent(message))
            }
            if let mailDraft = message.mailDraft {
                if mail == nil {
                    let answer = message.answer ?? message.file.flatMap { screen.chat.questionAnswers.pending[$0]?.answer }
                    MailDraftStatus(draft: mailDraft, picked: answer?.picked.first)
                }
            } else if message.docEdit == nil, message.fileRequest == nil, draft == nil, let choices = message.choices {
                QuestionCard(message: message, choices: choices)
            }
            if !opensFromCard {
                AttachmentsView(attachments: message.attachments, instance: screen.instance, ts: message.ts, message: message.key)
            }
            AnswerFooter(id: screen.readAloudID(message.key), ts: message.ts, source: source,
                         rating: message.rating, k: nil, file: message.file,
                         keepActions: asking, key: message.key, hovering: hovering, asksReply: !screen.archived,
                         reactionItem: .sent(message))
                .padding(.bottom, -Design.Footer.slack)     // keep the footer target within the card padding
        }
        .padding(Design.Space.s12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color.brand.opacity(0.06), in: RoundedRectangle(cornerRadius: Design.Radius.card, style: .continuous))
        .accessibilityElement(children: .contain)
        #if os(macOS)
        .onHover { hovering = $0 }
        #endif
    }
}

struct LaterItemView: View {
    let message: LaterItem
    @Environment(ChatScreenModel.self) private var screen
    @State private var editing = false

    private var canCancel: Bool {
        message.cancellable == true && message.cancelled == nil && !screen.archived
    }

    private var canEdit: Bool {
        message.editable == true && message.cancelled == nil && !screen.archived
    }

    private var showsEditor: Bool { editing && canEdit }

    private func cancel() {
        Task { await screen.chat.uncycle(message) }
    }

    /// Where the note stands: taken back, read in a cycle, or still in its inbox.
    private var status: String {
        if message.cancelled != nil { return String(localized: "cancelled") }
        return message.read ? String(localized: "read") : String(localized: "waiting")
    }

    /// Cancel's action while the note can still be taken back; none once it cannot.
    private var cancelAction: (() -> Void)? {
        guard canCancel && !showsEditor else { return nil }
        return { cancel() }
    }

    @ViewBuilder private var noteText: some View {
        if message.text.isEmpty {
            EmptyView()
        } else if message.cancelled != nil {
            Text(message.text).strikethrough().foregroundStyle(Color.textSecondary)
        } else {
            MessageOperatorText(text: message.text)
        }
    }

    private var footer: some View {
        HStack(spacing: Design.Space.s12) {
            Label(message.edited == nil ? "next cycle · \(status) · \(Stamp.time(message.ts))" :
                    "next cycle · \(status) · \(Stamp.time(message.ts)) · edited", systemImage: "moon")
                .font(Design.Text.metadata)
                .foregroundStyle(Color.textSecondary)
            if canEdit && !showsEditor {
                Button { editing = true } label: {
                    Text("Edit").font(Design.Text.pill).foregroundStyle(Color.brand).quietHitArea()
                }
                .buttonStyle(.plain)
                .accessibilityLabel("Edit the next-cycle note")
            }
            if let cancelAction {
                Button(action: cancelAction) {
                    Text("Cancel").font(Design.Text.pill).foregroundStyle(Color.brand).quietHitArea()
                }
                .buttonStyle(.plain)
                .accessibilityLabel("Cancel the next-cycle note")
            }
        }
    }

    var body: some View {
        ChipColumn {
            VStack(alignment: .trailing, spacing: Design.Space.s4) {
                VStack(alignment: .leading, spacing: Design.Space.inTurn) {
                    if showsEditor {
                        WaitingMessageEditor(instance: screen.instance, text: message.text,
                                             hasAttachments: !message.attachments.isEmpty) {
                            await screen.chat.recycle(message, $0)
                        } dismiss: {
                            editing = false
                        }
                    } else {
                        noteText
                    }
                    AttachmentsView(attachments: message.attachments, instance: screen.instance, ts: message.ts, message: message.key)
                    ChipRow(comments: message.comments)
                }
                .padding(.horizontal, Design.Space.s12)
                .padding(.vertical, 9)
                .background(Color.canvas, in: RoundedRectangle(cornerRadius: Design.Radius.chip, style: .continuous))
                .overlay {
                    if !message.read && message.cancelled == nil {
                        RoundedRectangle(cornerRadius: Design.Radius.chip, style: .continuous)
                            .strokeBorder(Color.textTertiary, style: StrokeStyle(lineWidth: 1, dash: [4, 3]))
                    }
                }
                .messageMenu(showsEditor ? "" : message.text, cancel: cancelAction, key: message.key,
                             reactionItem: showsEditor ? nil : .later(message))
                ReactionPills(item: .later(message))
                footer
            }
        }
        .onChange(of: canEdit) { if !canEdit { editing = false } }
        .accessibilityElement(children: .contain)
        .accessibilityLabel("You, for its next cycle")
    }
}

struct EndedView: View {
    let ended: EndedItem
    let archived: Bool
    @Environment(ChatScreenModel.self) private var screen

    var body: some View {
        VStack(spacing: Design.Space.s4) {
            if screen.chat.isEarlier {
                Text("Archived on \(Stamp.full(ended.ts)).")
            } else if screen.chat.content?.canReopen == true {
                Text("Archived \(Stamp.short(ended.ts)). Reopen it to go on here.")
                Button("Reopen") { Task { await screen.reopenConfirmed() } }
                    .buttonStyle(.borderedProminent).controlSize(.small)
            } else if archived || screen.chat.ref.cid != nil || screen.chat.content?.canReopen != nil {
                Text("Archived on \(Stamp.full(ended.ts)).")
            } else {
                Text("Ended \(Stamp.short(ended.ts)): journal write-up requested. Your next message starts a new conversation.")
            }
        }
        .font(.footnote)
        .foregroundStyle(Color.textSecondary)
        .multilineTextAlignment(.center)
        .frame(maxWidth: .infinity)
        .padding(.vertical, Design.Space.s4)
    }
}

/// Clear conversation (§7.4): the conversation started fresh here; what came before is under Show earlier messages.
struct ClearedView: View {
    let cleared: ClearedItem

    var body: some View {
        Text("Cleared \(Stamp.short(cleared.ts)): the conversation starts fresh from here.")
            .font(.footnote)
            .foregroundStyle(Color.textSecondary)
            .multilineTextAlignment(.center)
            .frame(maxWidth: .infinity)
            .padding(.vertical, Design.Space.s4)
    }
}

/// Lays small things out in lines, each centred on its line, wrapping as text does.
struct FlowLayout: Layout {
    var spacing: CGFloat = Design.Space.s8

    private struct Line {
        var views: [(view: LayoutSubview, size: CGSize, x: CGFloat)] = []
        var height: CGFloat = 0
    }

    private func lines(_ subviews: Subviews, width: CGFloat) -> [Line] {
        var lines = [Line()]
        var x: CGFloat = 0
        for view in subviews {
            var size = view.sizeThatFits(.unspecified)
            if size.width > width { size = view.sizeThatFits(ProposedViewSize(width: width, height: nil)) }
            if x > 0 && x + size.width > width {
                lines.append(Line())
                x = 0
            }
            lines[lines.count - 1].views.append((view, size, x))
            lines[lines.count - 1].height = max(lines[lines.count - 1].height, size.height)
            x += size.width + spacing
        }
        return lines
    }

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let width = proposal.width ?? .infinity
        let lines = lines(subviews, width: width)
        let widest = lines.compactMap { $0.views.last.map { $0.x + $0.size.width } }.max() ?? 0
        return CGSize(width: min(widest, width),
                      height: lines.map(\.height).reduce(0, +) + spacing * CGFloat(lines.count - 1))
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        var y = bounds.minY
        for line in lines(subviews, width: bounds.width) {
            for item in line.views {
                item.view.place(at: CGPoint(x: bounds.minX + item.x, y: y + (line.height - item.size.height) / 2),
                                proposal: ProposedViewSize(item.size))
            }
            y += line.height + spacing
        }
    }
}
