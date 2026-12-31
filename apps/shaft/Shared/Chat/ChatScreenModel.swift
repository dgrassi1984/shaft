import SHAFTKit
import SwiftUI
#if os(iOS)
import UIKit
#endif

/// What one chat screen shows over its store: the sheets (Select text, a rating's reason, documents, earlier chats),
/// focus requests for the composer and its quote cards, and the actions the feed's items call. One per chat screen;
/// the feed and the composer read it from the environment.
@MainActor
@Observable
final class ChatScreenModel {
    /// Text the Select text sheet shows and where it came from.
    struct Selecting: Identifiable, Equatable {
        let id = UUID()
        let text: String
        /// The document it comes from (`""`: the chat): a quote from a document says so (§6).
        var doc = ""
        var source = ""
        var card: String?
    }

    let chat: ChatStore
    let instance: String
    /// File preview for the chat's files and the documents' downloads.
    let preview: FilePreview

    var selecting: Selecting?
    /// A message being made a decision or open question of the thread's group.
    var deciding: Deciding?
    #if os(macOS) && DEBUG
    /// The driver's `group context`: the sheet the group's Context… opens.
    var devContext: GroupContextTarget?
    #endif

    struct Deciding: Identifiable {
        let group: CustomThreadGroup
        let cid: String
        let text: String
        var kind = GroupEntryKind.decision
        var id: String { cid }
    }
    var justClosedCard: String?
    var cardChat: CardsShownStore.Chat? {
        (chat.chatID ?? chat.ref.cid).map { CardsShownStore.Chat(instance: instance, id: $0) }
    }
    var cardsShown: CardsShown {
        cardChat.map { CardsShownStore.shared.shown(in: $0) } ?? CardsShown()
    }
    var rating: RatingTarget?
    /// The documents sheet (or inspector) and what it should open.
    var showDocuments = false
    var sidePanel: SidePanelKind = .documents
    var openDocument: String?
    /// The document on show in the panel: what opens again when the system reopens a panel it dropped in a turn of the
    /// device.
    var shownDocument: String?
    var openThread: String?
    /// The artifact to open in the side panel (a card's tap, a comment chip), taken by the artifacts panel.
    var openArtifactRequest: String?
    /// The artifact on show in the panel: it opens again when the Artifacts segment or the panel comes back.
    var shownArtifact: String?
    @ObservationIgnored weak var panelDeck: DeckHost?
    #if os(macOS) && DEBUG
    @ObservationIgnored var devDeleteArtifact: ((String) async -> Bool)?
    #endif
    private var deckContext: (looking: DeckLooking, position: DeckPosition)?
    private var lookingRemoved = false

    var deckLooking: DeckLooking? {
        guard !archived, sidePanel == .artifacts, let context = deckContext,
              shownArtifact == context.looking.slug, !lookingRemoved else { return nil }
        if documentsCover {
            #if os(iOS)
            return UIDevice.current.userInterfaceIdiom == .phone && !showDocuments ? context.looking : nil
            #else
            return nil
            #endif
        }
        return showDocuments ? context.looking : nil
    }

    var deckLookingLabel: String? {
        guard let looking = deckLooking, let position = deckContext?.position else { return nil }
        let slide = String(localized: "Slide \(position.index)", table: "Deck")
        let title = position.slideTitle.isEmpty ? slide : "\(slide) · \(position.slideTitle)"
        return looking.label(slide: title)
    }

    func updateDeckLooking(slug: String, position: DeckPosition) {
        guard !position.slide.isEmpty else { clearDeckLooking(slug: slug); return }
        guard position.mode == .edit || position.mode == .grid else { return }
        let looking = DeckLooking(slug: slug, slide: position.slide, selected: position.selected)
        if let previous = deckContext?.looking, previous.slug == slug, previous.slide == looking.slide,
           previous.selected.map(\.el) == looking.selected.map(\.el) {
            deckContext = (looking, position)
            return
        }
        lookingRemoved = false
        deckContext = (looking, position)
    }

    func removeDeckLooking() { lookingRemoved = true }

    func clearDeckLooking(slug: String) {
        if deckContext?.looking.slug == slug { deckContext = nil }
    }

    /// The documents folder on show (no document open): it opens again when the Documents segment comes back.
    var shownFolder: String?
    /// The documents cover the chat (a sheet on a phone) rather than sit beside it: then they close to show the
    /// composer after ↩ Reply, and the chat is not watched while they are open (`watch=0`, §4).
    var documentsCover = false
    var showEarlierChats = false
    var showInstanceSettings = false
    /// A Retry that asks first (`failure.retry.confirm`).
    var confirmRetry: FailureRetry?
    /// The composer's main field should take the keyboard.
    var focusComposerRequest = 0
    /// The chat just opened: the composer takes the keyboard once its field is made (Mac, iPad at full width).
    var focusComposerOnOpen = false
    /// A quote card's answer should take the keyboard (a message's own Reply).
    var focusQuoteRequest: Int?
    /// A quote card's answer should start dictating once drawn (the 🎙 beside a Reply or a Quote).
    var dictateQuoteRequest: Int?
    /// A send asked for from outside the composer (the Mac's menu: Queue after reply, Next cycle): the composer sends
    /// its draft in that mode, through its own send.
    var sendRequest: SendMode?
    /// Dictation started or stopped from outside the composer (the Mac's Chat → Dictate): the composer's 🎙 does it.
    var dictateRequest = 0
    /// Model… from the Mac's Chat menu: the composer opens its picker.
    var modelRequest = 0
    /// New chat asks first (the header's button, the Mac's menu).
    var confirmingNewChat = false
    var confirmingEnd = false
    var confirmingClear = false
    /// Voice mode is open (Talk, the Mac's Talk command). Closing it ends the session. Not closed by
    /// `dismissPresentations`: a notification for this chat keeps the conversation going, and one for another chat
    /// replaces this screen, which ends it.
    var showVoice = false

    /// Open an earlier chat of this instance by its id (a sent message's "re: «title»"); nil where none can open (an
    /// earlier chat on screen).
    let openEarlier: ((String) -> Void)?

    init(chat: ChatStore, openEarlier: ((String) -> Void)? = nil) {
        self.chat = chat
        instance = chat.instance
        preview = FilePreview(marksPDFs: !chat.isEarlier)       // an ended chat takes no messages
        self.openEarlier = openEarlier
    }

    var composerCovered = false
    /// The feed's "↓ Latest" pill was tapped: the feed goes to its end.
    var jumpToLatest = 0
    /// The "N questions waiting" strip was tapped: the feed goes to this question (its item key).
    var jumpToQuestion: String?
    var dismissRequest = 0

    /// Return to the chat for notification and link navigation.
    func dismissPresentations() {
        selecting = nil
        deciding = nil
        rating = nil
        showDocuments = false
        showEarlierChats = false
        showInstanceSettings = false
        confirmRetry = nil
        confirmingNewChat = false
        confirmingEnd = false
        confirmingClear = false
        preview.close()
        preview.error = nil
        dismissRequest += 1
    }

    /// Read-only: an earlier chat, or a thread that ended while on screen.
    var archived: Bool { chat.isEarlier || chat.content?.archived == true }

    /// Where the screen goes once the operator ended the thread it shows: the instance's Main (the screen's own
    /// `openMain`). Nil on Main, a chat before threads and an earlier chat, which stay on screen; nil again once the
    /// screen went (it holds the view's navigation, and an end that came back late must not take the operator from the
    /// chat they chose meanwhile).
    var leaveEnded: (() -> Void)?
    /// Open another conversation of this instance (e.g. following an artifact comment to its thread). Nil once the
    /// screen leaves so a late reply cannot move away from another chat.
    var openConversation: ((ChatRef) -> Void)?
    /// The same from an archived thread's page, which `openConversation` leaves nil: only Reopen moves away from it.
    var openReopened: ((ChatRef) -> Void)?
    @ObservationIgnored weak var threadStore: InstancesStore?

    /// Reopen: the archived thread is an open one again, shown as such.
    func reopenConfirmed() async {
        guard let cid = chat.chatID ?? chat.ref.cid, await chat.reopen() else { return }
        openReopened?(.thread(cid))
    }

    /// Archive thread, from the chat's menu or the Mac's: it asks first, unless the operator turned that off.
    func askToEnd() {
        if CloseConfirmation.asks { confirmingEnd = true } else { Task { await endConfirmed() } }
    }

    /// Archive (§7.3), confirmed in the chat's own menu. An ended thread is no longer open: the screen moves to Main, as
    /// closing it from the sidebar does, rather than stay on the thread as an earlier chat (2026-12-04).
    func endConfirmed() async {
        guard !ending else { return }
        ending = true
        defer { ending = false }
        await FieldDictation.stop(in: chat)
        guard await chat.end() else { return }
        leaveEnded?()
    }

    private var ending = false

    // MARK: Message actions

    /// The operator's group this thread is in, on a server whose groups carry a context.
    var contextGroup: CustomThreadGroup? {
        guard case .thread(let id) = chat.ref, let list = threadStore?.threads(instance),
              let gid = list.threads.first(where: { $0.id == id })?.groupID,
              let group = list.groups?.first(where: { $0.id == gid }), group.takesContext else { return nil }
        return group
    }

    /// An empty context summary cannot advertise memory support. Let the server answer in that case.
    var canSaveQuestion: Bool {
        guard let group = contextGroup, !archived else { return false }
        return group.context == nil || group.context?.questions != nil
    }

    func saveQuestion(_ text: String) {
        guard canSaveQuestion, let group = contextGroup, case .thread(let cid) = chat.ref else { return }
        deciding = Deciding(group: group, cid: cid, text: RenderedText.plain(text), kind: .question)
    }

    /// Confirm as Decision…: `text` is what the message says, or what is selected of it.
    func decide(_ text: String) {
        guard !archived, let group = contextGroup, case .thread(let cid) = chat.ref else { return }
        deciding = Deciding(group: group, cid: cid, text: RenderedText.plain(text))
    }

    func fork(key: String) {
        guard chat.confirmed, !archived, let store = threadStore, let cid = chat.ref.seenID ?? chat.chatID else { return }
        Task {
            await store.newThread(instance, fork: ThreadFork(cid: cid, key: key)) { [weak self, instance] ref in
                #if os(macOS)
                // Its own tab, so this chat stays where it is; behind, when another chat or page is in use by now (this
                // one may still be kept in memory).
                guard let main = LinkWindows.main else { return }
                main.openInTab(ChatSelection(instance, ref), background: self == nil || main.screen !== self)
                #else
                self?.openConversation?(ref)
                #endif
            }
        }
    }

    func replyIdentity(file: String?, k: Int?) -> String? {
        if let file { return file }
        guard let k, let cid = chat.chatID else { return nil }
        return "chat:\(cid):\(k)"
    }

    /// Reply on a whole message: its Markdown source as a quote card, its answer field focused.
    /// `dictate`: its answer starts dictating at once (the 🎙 beside Reply).
    func reply(with source: String, doc: String = "", file: String? = nil, card: String? = nil, dictate: Bool = false) {
        guard !archived else { return }
        let index = chat.addQuote(source.trimmingCharacters(in: .whitespacesAndNewlines), doc: doc, card: card)
        chat.draft.quotes[index].inReplyTo = file
        focusQuoteRequest = index
        // Not under Talk (the Mac's panel takes the composer's place): the card would start listening when it closes.
        if dictate && !showVoice { dictateQuoteRequest = index }
    }

    /// ↩ Reply or + Quote on a selection: a card. On a computer the new card's answer takes the keyboard; a phone or
    /// tablet keeps the keyboard as it is (down until an answer field is tapped).
    /// `dictate`: the card's answer starts dictating at once (the 🎙 beside the selection's Reply).
    func quote(_ selection: String, doc: String = "", card: String? = nil, dictate: Bool = false,
               replyTo: String? = nil) {
        guard !archived else { return }
        let text = selection.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return }
        let index = chat.addQuote(text, doc: doc, card: card)
        chat.draft.quotes[index].inReplyTo = replyTo
        #if os(macOS)
        focusQuoteRequest = index
        #else
        if dictate { focusQuoteRequest = index }
        #endif
        if dictate && !showVoice { dictateQuoteRequest = index }
    }

    func select(_ text: String, doc: String = "") {
        selecting = Selecting(text: text, doc: doc)
    }

    // MARK: Pinned cards

    func updatePinnedCards(autoOpen: Bool) {
        guard let cardChat else { return }
        CardsShownStore.shared.change(in: cardChat) { $0.update(chat.activeCards, autoOpen: autoOpen) }
    }

    func openPinnedCard(_ card: PinnedCard) {
        guard let cardChat else { return }
        CardsShownStore.shared.change(in: cardChat) { $0.open(card) }
    }

    func foldPinnedCard() {
        guard let cardChat else { return }
        CardsShownStore.shared.change(in: cardChat) { $0.fold() }
    }

    func closePinnedCard(_ card: PinnedCard) async {
        guard chat.confirmed, !archived, let cardChat, chat.activeCards.contains(where: { $0.id == card.id }) else { return }
        await chat.closeCard(card.id)
        guard self.cardChat == cardChat, chat.closedCards.contains(where: { $0.id == card.id }) else { return }
        if cardsShown.openID == card.id { foldPinnedCard() }
        justClosedCard = card.id
        Announce.say(String(localized: "Card closed"))
    }

    func makePinnedCardArtifact(_ card: PinnedCard) async {
        guard chat.confirmed, !archived, card.openTarget == nil, let cardChat,
              let confirmed = await chat.makeCardArtifact(card.id), self.cardChat == cardChat,
              let target = confirmed.openTarget else { return }
        openLinked(target)
    }

    func reopenPinnedCard(_ id: String) async {
        guard chat.confirmed, !archived, let cardChat else { return }
        if justClosedCard == id { justClosedCard = nil }
        await chat.reopenCard(id)
        if self.cardChat == cardChat, let card = chat.activeCards.first(where: { $0.id == id }) {
            openPinnedCard(card)
        }
    }

    func replyToPinnedCard(_ card: PinnedCard, dictate: Bool = false) {
        reply(with: card.body, card: card.id, dictate: dictate)
    }

    func selectPinnedCard(_ card: PinnedCard) {
        selecting = Selecting(text: RenderedText.plain(card.body), card: card.id)
    }

    func pinnedCardTitle(_ id: String) -> String? {
        let cards = chat.activeCards + chat.closedCards
        return cards.first { $0.id == id }?.title ?? chat.content?.cards.first { $0.id == id }?.title
            ?? cardsShown.title(of: id)
    }

    func togglePanel(_ kind: SidePanelKind) {
        if showDocuments && sidePanel == kind {
            closePanel()
        } else {
            choosePanel(kind)
        }
    }

    func choosePanel(_ kind: SidePanelKind) {
        leavePanelDeck(if: kind != sidePanel) {
            self.sidePanel = kind
            self.showDocuments = true
        }
    }

    private func leavePanelDeck(if leaving: Bool = true, _ action: @escaping () -> Void) {
        if leaving, let panelDeck { panelDeck.leave(action) }
        else { action() }
    }

    /// Close the panel at the operator's request. A covering panel keeps its selection when returning to the chat.
    func closePanel() {
        leavePanelDeck {
            if self.sidePanel == .artifacts && !self.documentsCover {
                self.openArtifactRequest = nil
                self.shownArtifact = nil
                if !self.archived { ThreadArtifacts.shared.remember(self.instance, self.chat.ref, slug: nil) }
            }
            self.showDocuments = false
        }
    }

    func openArtifact(_ slug: String, thread: String? = nil) {
        leavePanelDeck(if: slug != shownArtifact) {
            self.openThread = thread
            self.sidePanel = .artifacts
            self.openArtifactRequest = slug
            self.showDocuments = true
        }
    }

    /// What the conversation points at (a link, a card, a comment's chip): a tab on the Mac, else the side panel.
    func openLinked(_ path: String, thread: String? = nil) {
        #if os(macOS)
        LinkWindows.main?.openTab(.target(path, instance: instance), cid: chat.ref.cid, archived: archived,
                                  thread: thread, fromChat: true)
        #else
        openDocument(path, thread: thread)
        #endif
    }

    func openDocument(_ path: String, thread: String? = nil) {
        // A comment thread on an artifact names the artifact's folder (notes/artifacts/<slug>/), not a document
        if let slug = ArtifactTarget.slug(of: path) {
            openArtifact(slug, thread: thread)
            return
        }
        leavePanelDeck {
            self.sidePanel = .documents
            self.openDocument = path
            self.openThread = thread
            self.showDocuments = true
        }
    }

    // MARK: Ratings (§9)

    func react(_ item: FeedItem, emoji: String) {
        Task { await chat.react(item, emoji: emoji) }
    }

    func thumb(_ thumb: String, k: Int? = nil, file: String? = nil, current: Rating?) {
        guard chat.confirmed else { return }
        if let target = ratingActions(k: k, file: file).tap(thumb, current: current) { rating = target }
    }

    /// Send… on a kept rating: a delivery rating sends at once; any other opens the sheet with its reason filled in.
    func sendRating(_ current: Rating, k: Int? = nil, file: String? = nil) {
        guard chat.confirmed else { return }
        if let target = ratingActions(k: k, file: file).sending(current) { rating = target }
    }

    private func ratingActions(k: Int?, file: String?) -> RatingActions {
        RatingActions(
            rate: { [chat] thumb, reason, about in
                await chat.rate(k: k, file: file, thumb: thumb, reason: reason, about: about)
            },
            clear: { [chat] id in await chat.clearRating(id) },
            send: { [chat] id, reason in await chat.sendRating(id, reason: reason) },
            error: { [chat] in chat.actionError?.message }
        )
    }

    // MARK: Retry (§4.4)

    func retry(_ retry: FailureRetry) {
        guard chat.confirmed else { return }
        if retry.confirm != nil {
            confirmRetry = retry
        } else {
            Task { await chat.retryReply(retry) }
        }
    }
}
