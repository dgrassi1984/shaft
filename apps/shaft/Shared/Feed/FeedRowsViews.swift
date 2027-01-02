import SHAFTKit
import SwiftUI

/// One row of the feed (`FeedRows`): an item, a day, or what follows the conversation.
struct FeedRowView: View {
    let row: FeedRow
    let archived: Bool
    @Environment(ChatScreenModel.self) private var screen

    var body: some View {
        switch row {
        case .earlier(let count):
            Button { screen.chat.showEarlier() } label: {
                Text("Show the \(count) earlier messages")
                    .font(Design.Text.pill)
                    .foregroundStyle(Color.brand)
                    .padding(.horizontal, Design.Space.s12)
                    .padding(.vertical, Design.Space.s8)
                    .pill()
                    .quietHitArea()
            }
            .buttonStyle(.plain)
            .frame(maxWidth: .infinity)
        case .day(let date):
            DaySeparator(date: date)
        case .item(let item):
            FeedItemView(item: item, archived: archived)
        case .live(let reply):
            LiveReplyView(reply: reply)
        case .queued(let message):
            QueuedRow(message: message, archived: archived)
        case .pendingFeedback(let pending):
            PendingFeedbackRow(pending: pending)
        case .pendingEdits(let paths):
            PendingEditsRow(paths: paths)
        case .unsent(let entry):
            UnsentRow(entry: entry)
        }
    }
}

struct DaySeparator: View {
    let date: Date

    var body: some View {
        Text(Stamp.day(date))
            .font(.caption)
            .foregroundStyle(Color.textSecondary)
            .frame(maxWidth: .infinity)
            .accessibilityAddTraits(.isHeader)
    }
}

/// The reply running now (§4.6): flowing type as it streams, under one status line with its clock, what it is doing
/// now and its steps (tap: every step). Stop is the composer's while a reply runs.
struct LiveReplyView: View {
    let reply: Reply
    @Environment(ChatScreenModel.self) private var screen
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.dynamicTypeSize) private var dynamicTypeSize
    // The size of .caption, the row's font.
    #if os(macOS)
    @ScaledMetric(relativeTo: .caption) private var replySymbolSize: CGFloat = 10
    #else
    @ScaledMetric(relativeTo: .caption) private var replySymbolSize: CGFloat = 12
    #endif
    @State private var steps = false

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.inTurn) {
            if let said = reply.said, !said.isEmpty { SaidLines(lines: said) }
            if let now = reply.activity.last {
                Button { steps.toggle() } label: { status(now: now) }
                    .buttonStyle(.plain)
                    .accessibilityLabel("Now: \(now). \(reply.activity.count) steps")
                    .accessibilityHint(steps ? "Hides every step" : "Shows every step")
                if steps { ActivityList(activity: reply.activity).transition(.opacity) }
            } else {
                status(now: nil)
            }
            if !reply.answer.isEmpty {
                // Not a live region: VoiceOver would read it again at every refresh. The finished reply is announced.
                MessageMarkdown(source: PartialMarkdown.closed(reply.answer))
                    .environment(\.markdownStreaming, true)
                    .accessibilityAddTraits([])
            }
        }
        .motion(Design.Motion.spring, value: steps, reduce: reduceMotion)
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .contain)
        .accessibilityLabel("\(screen.instance) is replying")
    }

    /// One line, where what it is doing gives way to the clock and the steps; at the accessibility text sizes, where
    /// those alone would not fit, its parts stack.
    private func status(now: String?) -> some View {
        let large = dynamicTypeSize.isAccessibilitySize
        let layout = large ? AnyLayout(VStackLayout(alignment: .leading, spacing: Design.Space.s4))
                           : AnyLayout(HStackLayout(spacing: Design.Space.s4))
        return layout {
            HStack(spacing: Design.Space.s4) {
                PulsingSymbol(name: StateIcon.symbol("", replying: true), pointSize: replySymbolSize,
                              tint: .brand, medium: true)
                    .padding(.trailing, 2)
                TimelineView(.periodic(from: reply.started, by: 1)) { context in
                    Text("replying · \(Stamp.elapsed(since: reply.started, now: context.date))")
                }
            }
            .fixedSize()
            if let now {
                Text(large ? now : "· \(now)")
                    .lineLimit(1)
                    .layoutPriority(-1)
                Text(large ? stepCount : "· \(stepCount)")
                    .foregroundStyle(Color.textTertiary)
                    .fixedSize()
            }
        }
        .font(Design.Text.pill.monospacedDigit())
        .foregroundStyle(Color.textSecondary)
        .frame(maxWidth: .infinity, minHeight: Design.Space.s24 + Design.Space.s4, alignment: .leading)
        .contentShape(Rectangle())
    }

    private var stepCount: String {
        reply.activity.count == 1 ? "1 step" : "\(reply.activity.count) steps"
    }
}

/// What the instance said it is about to check or do while its tools run (the server's working lines, §4.6), in its own
/// words above the status line: the newest ones, quieter than an answer. They go when the answer comes; its steps keep
/// them.
struct SaidLines: View {
    let lines: [String]
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    static let shown = 3

    var body: some View {
        let recent = Array(Array(lines.enumerated()).suffix(Self.shown))     // keyed by place in the whole list
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            ForEach(recent, id: \.offset) { index, line in
                Text(line)
                    .font(.callout.italic())
                    .foregroundStyle(index == lines.count - 1 ? Color.textSecondary : Color.textTertiary)
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .transition(.opacity)
            }
        }
        .motion(Design.Motion.spring, value: lines.count, reduce: reduceMotion)
        .accessibilityElement(children: .combine)
    }
}

/// A message queued for after the reply (§4.7).
struct QueuedRow: View {
    let message: QueuedMessage
    let archived: Bool
    @Environment(ChatScreenModel.self) private var screen
    @State private var editing = false

    private var showsEditor: Bool { editing && !archived }

    var body: some View {
        ChipColumn {
            VStack(alignment: .trailing, spacing: Design.Space.s4) {
                VStack(alignment: .leading, spacing: Design.Space.inTurn) {
                    if let page = message.page {
                        Text("Written by the page “\(page.title)”", tableName: "PageMessage")
                            .font(Design.Text.metadata).foregroundStyle(Color.textSecondary)
                    }
                    if showsEditor {
                        WaitingMessageEditor(instance: screen.instance, text: message.text,
                                             hasAttachments: !message.attachments.isEmpty) {
                            await screen.chat.requeue(message.mid, $0)
                        } dismiss: {
                            editing = false
                        }
                    } else if !message.text.isEmpty {
                        OperatorTextView(text: message.text)
                    }
                    ForEach(Array(message.attachments.enumerated()), id: \.offset) { _, file in
                        FileChip(name: file.name, bytes: file.bytes)
                    }
                }
                .waitingChip()
                HStack(spacing: Design.Space.s12) {
                    Label(message.edited == nil ? "queued — sent when this reply ends" :
                            "queued — sent when this reply ends · edited", systemImage: "clock")
                        .font(Design.Text.metadata)
                        .foregroundStyle(Color.textSecondary)
                    if let model = message.model {
                        Text("for \(model.name)").font(Design.Text.metadata).foregroundStyle(Color.textSecondary)
                    }
                    if !archived && !showsEditor {
                        if message.page == nil {
                            Button { editing = true } label: {
                                Text("Edit").font(Design.Text.pill).foregroundStyle(Color.brand).quietHitArea()
                            }
                            .buttonStyle(.plain)
                            .accessibilityLabel("Edit the queued message")
                        }
                        Button { Task { await screen.chat.unqueue(message.mid) } } label: {
                            Text("Cancel").font(Design.Text.pill).foregroundStyle(Color.brand).quietHitArea()
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("Cancel the queued message")
                    }
                }
            }
        }
        .onChange(of: archived) { if archived { editing = false } }
    }
}

struct WaitingMessageEditor: View {
    let instance: String
    let hasAttachments: Bool
    let save: @MainActor (String) async -> Bool
    let dismiss: @MainActor () -> Void
    @State private var text: String
    @State private var dictation = FieldDictation()
    @State private var finishing = false
    @State private var cancelled = false
    @State private var saving = false
    @FocusState private var focused: Bool

    init(instance: String, text: String, hasAttachments: Bool, save: @escaping @MainActor (String) async -> Bool,
         dismiss: @escaping @MainActor () -> Void) {
        _text = State(initialValue: text)
        self.instance = instance
        self.hasAttachments = hasAttachments
        self.save = save
        self.dismiss = dismiss
    }

    private var canSave: Bool {
        !saving && !finishing && (dictation.hasPendingAudio || holdsSomething)
    }

    private var holdsSomething: Bool {
        hasAttachments || !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    var body: some View {
        VStack(alignment: .trailing, spacing: Design.Space.s4) {
            HStack(alignment: .bottom, spacing: Design.Space.s4) {
                TextField("Message text", text: $text, axis: .vertical)
                    .textFieldStyle(.plain)
                    .lineLimit(2...8)
                    .focused($focused)
                DictateButton(dictation, text: $text, instance: instance)
            }
            .disabled(saving || finishing)
            HStack(spacing: Design.Space.s12) {
                Button {
                    stopDictation()
                    dismiss()
                } label: { Text("Discard").quietHitArea() }
                    .disabled(saving)
                    #if os(macOS)
                    .keyboardShortcut(focused ? .cancelAction : nil)
                    #endif
                Button(action: submit) { Text("Save").quietHitArea() }
                    .disabled(!canSave)
                    #if os(macOS)
                    .keyboardShortcut(focused ? KeyboardShortcut(.return, modifiers: .command) : nil)
                    #endif
            }
            .font(Design.Text.pill)
            .foregroundStyle(Color.brand)
            .buttonStyle(.plain)
        }
        .onAppear { focused = true }
        .onDisappear(perform: stopDictation)
    }

    private func stopDictation() {
        cancelled = true
        dictation.stopNow()
    }

    private func submit() {
        guard canSave else { return }
        cancelled = false
        finishing = true
        Task {
            guard await dictation.finishForSend(timeout: .seconds(4)), !cancelled else {
                finishing = false
                return
            }
            finishing = false
            guard holdsSomething else { return }
            saving = true
            if await save(text) {
                dismiss()
            } else {
                saving = false
                focused = true
            }
        }
    }
}

/// "👎 on its reply of 14:06 goes with your next message", × (§4.8).
struct PendingFeedbackRow: View {
    let pending: PendingFeedback
    @Environment(ChatScreenModel.self) private var screen

    var body: some View {
        HStack(spacing: 6) {
            Image(systemName: "hand.thumbsdown").accessibilityHidden(true)
            Text("on its reply of \(Stamp.time(pending.replyTs)) goes with your next message")
            Spacer(minLength: 0)
            Button { Task { await screen.chat.unpend(pending.id) } } label: { QuietIcon(symbol: "xmark") }
                .buttonStyle(.plain)
                .accessibilityLabel("Keep it, but not with the next message")
        }
        .font(.footnote)
        .foregroundStyle(Color.textSecondary)
        .padding(.leading, Design.Space.s12)
        .padding(.trailing, Design.Space.s4)
        .padding(.vertical, Design.Space.s4)
        .elevatedBlock()
    }
}

/// "✎ Your changes to … go to <n> with your next message".
struct PendingEditsRow: View {
    let paths: [String]
    @Environment(ChatScreenModel.self) private var screen

    var body: some View {
        Label("Your changes to \(paths.joined(separator: ", ")) go to \(screen.instance) with your next message",
              systemImage: "pencil")
            .font(.footnote)
            .foregroundStyle(Color.textSecondary)
            .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// A message on its way, or not sent (the outbox): Retry with its `mid`, Edit (back into the composer), Discard.
struct UnsentRow: View {
    let entry: OutboxEntry
    @Environment(ChatScreenModel.self) private var screen

    var body: some View {
        ChipColumn {
            VStack(alignment: .trailing, spacing: Design.Space.s4) {
                VStack(alignment: .leading, spacing: Design.Space.inTurn) {
                    let text = QuoteText.compose(entry.text, quotes: entry.quotes)
                    if !text.isEmpty { OperatorTextView(text: text) }
                    ForEach(entry.files) { file in FileChip(name: file.name, bytes: file.bytes) }
                }
                .operatorChip()
                if entry.state == .sending {
                    Label(mode, systemImage: "arrow.up.circle")
                        .font(Design.Text.metadata)
                        .foregroundStyle(Color.textSecondary)
                } else {
                    Text("not sent: \(entry.reason ?? "unknown")")
                        .font(Design.Text.metadata)
                        .foregroundStyle(Color.warning)
                        .multilineTextAlignment(.trailing)
                    FlowLayout(spacing: Design.Space.s16) {
                        textButton("Retry", colour: .brand) { Task { await screen.chat.retry(entry.mid) } }
                        if entry.replyTarget == nil {
                            textButton("Edit", colour: .brand) { screen.chat.editUnsent(entry.mid) }
                        }
                        textButton("Discard", colour: .danger) { screen.chat.discardUnsent(entry.mid) }
                    }
                    .frame(minHeight: Design.Space.s24 + Design.Space.s4)
                }
            }
        }
        .accessibilityElement(children: .contain)
    }

    private func textButton(_ title: LocalizedStringKey, colour: Color, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(title).font(Design.Text.pill).foregroundStyle(colour).quietHitArea()
        }
        .buttonStyle(.plain)
        .fixedSize()                 // at the largest text a word wraps to the next line whole, never mid-word
    }

    var mode: String {
        switch entry.mode {
        case .now: "sending…"
        case .queue: "queueing…"
        case .background: "sending for its next cycle…"
        }
    }
}
