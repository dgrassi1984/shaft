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
                    .padding(.horizontal, Design.Space.gutter)
                }
                .scrollIndicators(.never)
                .onChange(of: shown.openID, initial: true) { _, id in
                    if let id { reader.scrollTo(id) }
                }
            }
            if let card = cards.first(where: { $0.id == shown.openID }) {
                OpenPinnedCard(card: card, bodyLimit: bodyLimit)
                    .id(card.id)
                    .padding(.horizontal, Design.Space.gutter)
            }
        }
        .padding(.vertical, Design.Space.s4)
        .background(Color.canvas)
    }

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
            .frame(minHeight: Design.Header.height)
            .background(open ? Color.rowSelected : Color.elevated, in: Capsule())
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(Text(card.title))
        .accessibilityHint(open ? Text("Folds the card") : Text("Expands the card"))
        .accessibilityValue(changed ? Text("New or updated") : Text(""))
        .accessibilityAddTraits(open ? .isSelected : [])
    }
}

private struct OpenPinnedCard: View {
    let card: PinnedCard
    let bodyLimit: CGFloat
    @Environment(ChatScreenModel.self) private var screen
    @Environment(\.dynamicTypeSize) private var typeSize

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            let layout = typeSize.isAccessibilitySize
                ? AnyLayout(VStackLayout(alignment: .leading, spacing: Design.Space.s4))
                : AnyLayout(HStackLayout(alignment: .top, spacing: Design.Space.s8))
            layout {
                VStack(alignment: .leading, spacing: Design.Space.s4) {
                    Text(card.title)
                        .font(.headline)
                        .lineLimit(3)
                        .accessibilityAddTraits(.isHeader)
                    Text("Updated \(Stamp.short(card.updated))")      // a live relative time would redraw the chat each second
                        .font(Design.Text.metadata)
                        .foregroundStyle(Color.textSecondary)
                        .accessibilityLabel(Text("Updated \(Stamp.full(card.updated))"))
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                controls
            }
            .padding(.horizontal, Design.Space.s12)
            .padding(.top, Design.Space.s4)

            ViewThatFits(in: .vertical) {
                markdown
                ScrollView { markdown }
            }
            .frame(maxHeight: bodyLimit)
        }
        .foregroundStyle(Color.textPrimary)
        .elevatedBlock()
    }

    private var markdown: some View {
        MarkdownText(source: card.body)
            .readingTextSize()
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, Design.Space.s12)
            .padding(.bottom, Design.Space.s4)
            .environment(\.openURL, OpenURLAction { url in
                if let path = ChatLink.document(url) {
                    screen.openDocument(path)
                    return .handled
                }
                return ChatLink.opensOutside(url) ? .systemAction : .discarded
            })
    }

    private var controls: some View {
        HStack(spacing: Design.Space.s4) {
            Menu {
                if !screen.archived {
                    Button("Reply") { screen.replyToPinnedCard(card) }
                }
                Button("Select text") { screen.selectPinnedCard(card) }
                Button("Copy") { Clipboard.copy(card.body) }
                if let target = openTarget {
                    Button("Open") { screen.openDocument(target) }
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

    private var openTarget: String? {
        let artifact = card.open.hasSuffix("/") ? card.open : card.open + "/"
        if let slug = ArtifactTarget.slug(of: artifact), slug != ".", slug != ".." { return artifact }
        let prefix = "notes/docs/"
        guard card.open.hasPrefix(prefix) else { return nil }
        let path = card.open.dropFirst(prefix.count)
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
