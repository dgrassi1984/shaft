import SHAFTKit
import SwiftUI

struct PinnedCardsBar: View {
    let cards: [PinnedCard]
    let shown: CardsShown
    let bodyLimit: CGFloat
    @Environment(ChatScreenModel.self) private var screen

    var body: some View {
        VStack(spacing: Design.Space.s4) {
            ScrollViewReader { reader in
                ScrollView(.horizontal) {
                    HStack(spacing: Design.Space.s8) {
                        ForEach(cards) { card in
                            chip(card).id(card.id)
                        }
                    }
                }
                .scrollIndicators(.never)
                .onChange(of: shown.openID, initial: true) { _, id in
                    if let id { reader.scrollTo(id) }
                }
            }
            if let card = cards.first(where: { $0.id == shown.openID }) {
                OpenPinnedCard(card: card, bodyLimit: bodyLimit)
                    .id(card.id)
            }
        }
        .padding(.vertical, Design.Space.s4)
        // The feed's own column, which keeps the gutter: padded here too, the cards sat a gutter inside the messages.
        .readingColumn()
        .background(Color.canvas)
    }

    /// A finger's target around the chip, which is drawn smaller.
    #if os(iOS)
    private static let target: CGFloat = 44
    #else
    private static let target: CGFloat = 32
    #endif

    private func chip(_ card: PinnedCard) -> some View {
        let open = card.id == shown.openID
        let changed = shown.hasUpdate(card)
        return Button {
            if open { screen.foldPinnedCard() }
            else { screen.openPinnedCard(card) }
        } label: {
            HStack(spacing: Design.Space.s8) {
                Image(systemName: "pin").accessibilityHidden(true)
                Text(card.title).lineLimit(1)
                if changed {
                    Circle().fill(Color.brand).frame(width: 6, height: 6).accessibilityHidden(true)
                }
            }
            .font(Design.Text.pill)
            .foregroundStyle(Color.textPrimary)
            .padding(.horizontal, Design.Space.s12)
            .frame(minHeight: Design.Space.s24 + Design.Space.s8)
            .background(open ? Color.rowSelected : Color.elevated, in: Capsule())
            .frame(minHeight: Self.target)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(Text(card.title))
        .accessibilityHint(open ? Text("Folds the card") : Text("Expands the card"))
        .accessibilityValue(changed ? Text("New or updated") : Text(""))
        .accessibilityAddTraits(open ? .isSelected : [])
    }
}

/// The card's text selects in place on the Mac and through Select text in the long-press menu on iOS.
private struct OpenPinnedCard: View {
    let card: PinnedCard
    let bodyLimit: CGFloat
    @Environment(ChatScreenModel.self) private var screen
    #if os(macOS)
    @Environment(\.openWindow) private var openWindow
    #endif
    /// The body's own height: the card is as tall as its text, up to `bodyLimit`, and scrolls past it. A `maxHeight`
    /// alone took the whole limit for three lines.
    @State private var bodyHeight: CGFloat?

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: Design.Space.s8) {
                VStack(alignment: .leading, spacing: 0) {
                    // Its title is on the chip, just above.
                    Text("Updated \(Stamp.short(card.updated))")      // a live relative time would redraw the chat each second
                        .font(Design.Text.metadata)
                        .foregroundStyle(Color.textSecondary)
                        .accessibilityLabel(Text("\(card.title), updated \(Stamp.full(card.updated))"))
                        .accessibilityAddTraits(.isHeader)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                controls
            }
            .padding(.leading, Design.Space.s12)

            ScrollView {
                markdown.onGeometryChange(for: CGFloat.self) { $0.size.height } action: { bodyHeight = $0 }
            }
            .scrollBounceBehavior(.basedOnSize)
            .frame(height: min(bodyHeight ?? bodyLimit, bodyLimit))
        }
        .foregroundStyle(Color.textPrimary)
        .elevatedBlock()
    }

    private var markdown: some View {
        MessageMarkdown(source: card.body)
            .readingTextSize()
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, Design.Space.s12)
            .padding(.bottom, Design.Space.s12)
            .environment(\.quoteSource, "From the card “\(card.title)”")
            #if os(iOS)
            .contentShape(.contextMenuPreview, .rect(cornerRadius: Design.Radius.card))
            .contextMenu {
                Button { Clipboard.copy(card.body) } label: { Label("Copy", systemImage: "doc.on.doc") }
                if !screen.archived {
                    Button { screen.replyToPinnedCard(card) } label: {
                        Label("Reply", systemImage: "arrowshape.turn.up.left")
                    }
                    Button { screen.replyToPinnedCard(card, dictate: true) } label: {
                        Label("Reply by Dictating", systemImage: "mic")
                    }
                }
                Button { screen.selectPinnedCard(card) } label: {
                    Label("Select text", systemImage: "selection.pin.in.out")
                }
            }
            #endif
    }

    private var controls: some View {
        HStack(spacing: Design.Space.s4) {
            Menu {
                if !screen.archived {
                    Button("Reply") { screen.replyToPinnedCard(card) }
                    Button { screen.replyToPinnedCard(card, dictate: true) } label: {
                        Label("Reply by Dictating", systemImage: "mic")
                    }
                }
                Button("Select text") { screen.selectPinnedCard(card) }
                Button("Copy") { Clipboard.copy(card.body) }
                if let target = card.openTarget {
                    Button("Open") {
                        #if os(macOS)
                        screen.openClickedTarget(target, using: openWindow)
                        #else
                        screen.openDocument(target)
                        #endif
                    }
                } else if !screen.archived {
                    Button("Make artifact") { Task { await screen.makePinnedCardArtifact(card) } }
                }
            } label: {
                Image(systemName: "ellipsis")
                    .frame(width: Design.Header.height, height: Design.Header.height)
                    .contentShape(Rectangle())
            }
            .iconMenu()
            .accessibilityLabel("Card actions")
            if !screen.archived {
                Button {
                    Task { await screen.closePinnedCard(card) }
                } label: {
                    Image(systemName: "xmark")
                        .frame(width: Design.Header.height, height: Design.Header.height)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel("Close card")
            }
        }
        .foregroundStyle(Color.textSecondary)
    }
}

extension PinnedCard {
    var openTarget: String? {
        let artifact = open.hasSuffix("/") ? open : open + "/"
        if let slug = ArtifactTarget.slug(of: artifact), slug != ".", slug != ".." { return artifact }
        let prefix = "notes/docs/"
        guard open.hasPrefix(prefix) else { return nil }
        let path = open.dropFirst(prefix.count)
        guard !path.isEmpty, path.split(separator: "/", omittingEmptySubsequences: false).allSatisfy({
            !$0.isEmpty && $0 != "." && $0 != ".."
        }) else { return nil }
        return String(path)
    }
}

struct CardClosedStatus: View {
    let undo: () -> Void

    var body: some View {
        HStack(spacing: Design.Space.s8) {
            Image(systemName: "checkmark.circle").accessibilityHidden(true)
            Text("Card closed")
                .frame(maxWidth: .infinity, alignment: .leading)
            Button(action: undo) {
                Text("Undo")
                    .foregroundStyle(Color.brand)
                    .frame(minWidth: Design.Header.height, minHeight: Design.Header.height)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
        }
        .font(.footnote)
        .foregroundStyle(Color.textSecondary)
        .padding(.horizontal, Design.Space.gutter)
    }
}
