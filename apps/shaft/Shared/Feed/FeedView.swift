import os
import SHAFTKit
import SwiftUI

/// The conversation, scrolled: it lands on the last message and stays there while what loads after grows the feed or
/// moves it (pictures, the reply streaming, the keyboard), until the operator scrolls up. Scrolled up, a new message
/// below shows "↓ New below", in the fade above the composer. It reports when the end of the
/// newest item is on screen, which is when the chat may be marked seen.
struct FeedView: View {
    let feed: Feed
    let rows: [FeedRow]
    let openThread: (ChatRef) -> Void
    /// The end of the newest item is on screen (or not): the chat screen marks the chat seen.
    var newestVisible: (Bool) -> Void
    @Environment(ChatScreenModel.self) private var screen
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    /// Lands on the end by `bottomID`, never by the bottom edge: the lazy feed's height is an estimate until its rows are
    /// measured, and its bottom edge can lie past the last row, where nothing is built until a scroll (a blank chat).
    @State private var position = ScrollPosition(id: Self.bottomID, anchor: .bottom)
    /// Where the reader is relative to the feed's end, in the bands the feed acts on: only a change of band updates the
    /// view (a distance in points re-evaluated the whole feed on every scroll event).
    @State private var end = FeedEnd()
    /// Counts the times the feed was sent to its end: each is followed until it has landed (`land`).
    @State private var landings = 0
    /// The distance SwiftUI last worked out, kept as it works it out: `end` hears of it through an action that SwiftUI
    /// skips when it would run several times in one frame, and can be left with an earlier one.
    @State private var latest = OSAllocatedUnfairLock(initialState: FeedEnd.Distance.atEnd)
    /// Which row's end is on screen. Keyed by row, so a report from the row that was newest cannot speak for the new one,
    /// whichever order the two arrive in.
    @State private var endOnScreen: String?
    /// The last row whose end is on screen: at the feed's end it must be the last one, else the lazy feed is at an
    /// estimated end where nothing is built (a blank chat).
    @State private var lastOnScreen: String?
    /// Landings made for a feed that drew nothing at its end, since its last row was last on screen.
    @State private var rescues = 0
    /// "Show the N earlier messages" was tapped: land on the first of them once they are there.
    @State private var toTop = false

    private var metrics = FeedMetrics()
    /// The reading width and the space between turns (Settings → Appearance).
    private var style = ReadingStyle()

    /// The foot of the feed: its end is the feed's end.
    private static let bottomID = "feed-bottom"
    private static let log = Logger(subsystem: "SHAFT", category: "Feed")

    var body: some View {
        let newest = FeedRows.newestKey(feed)
        ScrollView {
            // Lazy: a chat opens with only the rows on screen built (each message's text is rendered and measured as
            // it is built: 80 turns of real answers held the main thread 650 ms per switch when all were built).
            LazyVStack(alignment: .leading, spacing: style.spacing.turn) {
                if let fork = feed.content?.chat?.forked {
                    forkQuote(fork)
                        .frame(maxWidth: style.measure, alignment: .leading)
                        .frame(maxWidth: .infinity)
                        .padding(.horizontal, Design.Space.gutter)
                } else if !screen.archived && rows.allSatisfy({ if case .day = $0 { true } else { false } }) {
                    EmptyChat(instance: feed.instance, main: screen.chat.ref.isFrom).padding(.horizontal, Design.Space.gutter)
                }
                ForEach(rows) { row in
                    // Each row keeps its own margins, capped and centred on the column (spec §5).
                    FeedRowView(row: row, archived: screen.archived)
                        .frame(maxWidth: style.measure, alignment: .leading)
                        .frame(maxWidth: .infinity)
                        .padding(.horizontal, Design.Space.gutter)
                        .id(row.id)
                        .background(alignment: .bottom) {
                            if let newest, row.id == newest {
                                Color.clear.frame(height: 1)
                                    .id(newest)
                                    .onScrollVisibilityChange { visible in
                                        if visible { endOnScreen = newest } else if endOnScreen == newest { endOnScreen = nil }
                                    }
                            }
                        }
                        .background(alignment: .bottom) {
                            if row.id == rows.last?.id {
                                Color.clear.frame(height: 1)
                                    .onScrollVisibilityChange { visible in
                                        if visible { lastOnScreen = row.id } else if lastOnScreen == row.id { lastOnScreen = nil }
                                    }
                            }
                        }
                }
                // The foot: the feed's end is this view's end, so scrolling to it by id lands on the very end. At rest at
                // either end nothing lies in the fades (`feedEdges`): the turn's spacing above counts towards the foot.
                Color.clear.frame(height: max(metrics.fade - style.spacing.turn + 1, 1)).id(Self.bottomID)
            }
            .padding(.top, metrics.fade)
            .scrollTargetLayout()
        }
        .readingTextSize()
        .foregroundStyle(Color.textPrimary)
        .background(Color.canvas)
        .scrollPosition($position)
        .defaultScrollAnchor(.bottom, for: .initialOffset)
        .scrollDismissesKeyboard(.interactively)
        .onScrollGeometryChange(for: FeedEnd.Distance.self) { [latest] geometry in
            let distance = Self.distance(geometry)
            latest.withLock { $0 = distance }
            return distance
        } action: { _, new in
            end.measured(new)
        }
        .onScrollGeometryChange(for: FeedHeight.self) { geometry in
            FeedHeight(content: geometry.contentSize.height, viewport: geometry.containerSize.height,
                       topInset: geometry.contentInsets.top, bottomInset: geometry.contentInsets.bottom)
        } action: { _, _ in
            // Card and composer insets can change while a reply streams. Leave a reader's offset alone.
            if end.follows { stickToBottom() }
        }
        .onScrollPhaseChange { _, phase, context in
            switch phase {
            case .tracking: end.moving(touched: true)
            case .interacting: end.moving(touched: false)
            case .idle, .decelerating: if end.released(at: Self.distance(context.geometry)) { stickToBottom() }
            default: end.animating()
            }
        }
        .onChange(of: newest != nil && endOnScreen == newest, initial: true) { _, onScreen in newestVisible(onScreen) }
        .onChange(of: screen.chat.showingAll) { _, all in
            guard all else { return }
            end.left()
            toTop = true
        }
        .onChange(of: rows.first?.id) { _, _ in
            guard toTop else { return }
            toTop = false
            position.scrollTo(edge: .top)
        }
        .onChange(of: rows.last?.id) { _, _ in
            if end.arrived() {
                stickToBottom()
                landings += 1
            }
        }
        .onChange(of: screen.jumpToQuestion) { _, key in
            guard let key else { return }
            end.left()
            withAnimation(reduceMotion ? nil : .default) { position.scrollTo(id: key, anchor: .top) }
            screen.jumpToQuestion = nil
        }
        .onChange(of: screen.jumpToLatest) {
            end.jumped()
            withAnimation(reduceMotion ? nil : .default) { position.scrollTo(id: Self.bottomID, anchor: .bottom) }
            landings += 1
        }
        .task(id: landings) { await land() }
        .task(id: stranded) {
            guard stranded else { return }
            try? await Task.sleep(for: .milliseconds(300))      // a row being measured shows in a frame or two
            guard !Task.isCancelled, stranded else { return }
            guard rescues < 3 else {
                // What the next blank chat needs to be understood: it is left following its end with nothing drawn.
                Self.log.notice("feed stranded after 3 rescues: \(state, privacy: .public)")
                return
            }
            rescues += 1
            end.jumped()
            landings += 1
        }
        .onChange(of: lastOnScreen) { _, row in if row != nil { rescues = 0 } }
        // The pill is read from `end` here, never copied to the chat screen: a copy made with `onChange` missed an update
        // and stayed over the last lines (`FeedEnd`).
        .feedEdges(pillVisible: end.pill != nil) {
            if let pill = end.pill {
                LatestPillButton(pill: pill) { screen.jumpToLatest += 1 }
                    .transition(.opacity)
            }
        }
    }

    private func forkQuote(_ fork: ForkedFrom) -> some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            Button {
                if let ref = ChatRef(cid: fork.cid) { openThread(ref) }
            } label: {
                Text("From «\(fork.title)»")
                    .font(Design.Text.pill)
                    .foregroundStyle(Color.brand)
                    .quietHitArea()
            }
            .buttonStyle(.plain)
            Text(fork.text)
                .font(.callout)
                .foregroundStyle(Color.textSecondary)
                .lineLimit(4)
        }
        .padding(.leading, Design.Space.s8)
        .overlay(alignment: .leading) { AccentBar() }
        .padding(Design.Space.s8)
        .frame(maxWidth: .infinity, alignment: .leading)
        .elevatedBlock()
    }

    private struct FeedHeight: Equatable {
        let content: CGFloat
        let viewport: CGFloat
        let topInset: CGFloat
        let bottomInset: CGFloat
    }

    /// How far the end of the feed is below the visible part.
    private nonisolated static func distance(_ geometry: ScrollGeometry) -> FeedEnd.Distance {
        FeedEnd.Distance(geometry.contentSize.height + geometry.contentInsets.bottom - geometry.visibleRect.maxY)
    }

    /// Following its end with the last row not on screen: the lazy feed lies where it has built nothing and is blank. A
    /// resize or a panel opening can leave it there, with no move under way to see through.
    private var stranded: Bool {
        end.follows && !end.landing && lastOnScreen != rows.last?.id && !rows.isEmpty
    }

    /// Sees a move to the end through. The lazy feed places its foot by estimated heights: rows measured on arrival can
    /// leave the feed short of its end with nothing more to report, a paragraph hidden below and no pill to say so, or past
    /// its last row, where it draws nothing.
    private func land() async {
        let move = landings
        func hear() -> FeedEnd.Distance {
            let distance = latest.withLock { $0 }
            if distance != end.distance { end.measured(distance) }
            return distance
        }
        var rests = 0
        var moves = 0
        try? await Task.sleep(for: .milliseconds(300))       // the jump's animation
        for _ in 0..<40 where rests < 3 {
            guard !Task.isCancelled, move == landings, end.landing else { return }
            let there = hear() == .atEnd && lastOnScreen == rows.last?.id
            if !there {
                moves += 1
                // The foot can lie past rows the feed has not built, and going to it again changes nothing. The last row
                // is built to be gone to; the foot is then right below it.
                if moves.isMultiple(of: 3), let last = rows.last?.id { stick(to: last) } else { stickToBottom() }
            } else if rests == 0 {
                // "At the end" allows for some points, and the last line could rest in the fade.
                stickToBottom()
            }
            rests = there ? rests + 1 : 0
            try? await Task.sleep(for: .milliseconds(50))
        }
        guard !Task.isCancelled, move == landings, end.landing else { return }
        _ = hear()
        end.landed()
        if rests < 3 || moves > 5 {
            Self.log.notice("feed \(rests < 3 ? "did not land" : "landed", privacy: .public) after \(moves) moves: \(state, privacy: .public)")
        }
    }

    /// The feed's landing state, for the log: no message text, only where it is and what it has drawn.
    private var state: String {
        let lastShown = lastOnScreen != nil && lastOnScreen == rows.last?.id
        return "distance \(latest.withLock { $0 }), rows \(rows.count), last row on screen \(lastShown), "
            + "rescues \(rescues), follows \(end.follows)"
    }

    private func stickToBottom() { stick(to: Self.bottomID) }

    private func stick(to id: String) {
        var transaction = Transaction()
        transaction.disablesAnimations = true
        withTransaction(transaction) { position.scrollTo(id: id, anchor: .bottom) }
    }
}

/// "↓ Latest", or "↓ New below" with a message waiting: above the composer, with the feed fading out above it.
struct LatestPillButton: View {
    let pill: FeedEnd.Pill
    var action: () -> Void
    private var metrics = FeedMetrics()
    #if DEBUG
    /// Whether one is on screen, for the Mac dev driver's `feedgeom`.
    static var drawn = false
    #endif

    init(pill: FeedEnd.Pill, action: @escaping () -> Void) {
        self.pill = pill
        self.action = action
    }

    var body: some View {
        Button(action: action) {
            Label(pill == .newBelow ? "New below" : "Latest", systemImage: "arrow.down")
                .font(Design.Text.pill)
                .foregroundStyle(pill == .newBelow ? Color.brand : Color.textPrimary)
                .padding(.horizontal, Design.Space.s12)
                .frame(minHeight: metrics.pillHeight)
                .quietHitArea()
        }
        .buttonStyle(.plain)
        .floatingPill()
        .accessibilityLabel(pill == .newBelow ? "New messages below" : "Scroll to the latest message")
        #if DEBUG
        .onAppear { Self.drawn = true }
        .onDisappear { Self.drawn = false }
        #endif
    }
}

private extension View {
    /// The system's glass on a floating control, on solid `canvas`. Solid `elevated` under Reduce Transparency.
    func floatingPill() -> some View { modifier(FloatingPill()) }
}

private struct FloatingPill: ViewModifier {
    @Environment(\.accessibilityReduceTransparency) private var reduceTransparency

    func body(content: Content) -> some View {
        if reduceTransparency {
            content
                .background(Color.elevated, in: .capsule)
                .overlay { Capsule().strokeBorder(Color.hairline) }     // it may float over an `elevated` block
        } else {
            content
                .glassEffect(.regular.interactive(), in: .capsule)
                .background(Color.canvas, in: .capsule)
        }
    }
}

/// "Chat with <n>": no chat shown (§4.2 `chat` null).
struct EmptyChat: View {
    let instance: String
    var main = false

    var body: some View {
        VStack(spacing: Design.Space.inTurn) {
            ShaftMark()
            Text("Chat with \(instance)").font(.title3.weight(.semibold))
            if main {
                Text("Your conversation with \(instance). What it sends from its cycles lands here too. For a separate topic, start a thread.")
                    .font(.callout).foregroundStyle(Color.textSecondary)
            } else {
                Text("Your message starts a new conversation.").font(.callout).foregroundStyle(Color.textSecondary)
            }
        }
        .frame(maxWidth: .infinity)
        .padding(.vertical, 40)
    }
}
