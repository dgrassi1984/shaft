import Foundation
import Observation
import SHAFTKit

/// Presentation on this device. A known card can still have an unread first revision.
struct CardsShown: Codable, Equatable {
    private struct Revision: Codable, Equatable {
        let id: String
        let title: String
        let seen: Int?
    }

    private(set) var openID: String?
    private var revisions: [Revision] = []
    private static let revisionLimit = 128

    func hasUpdate(_ card: PinnedCard) -> Bool {
        card.id != openID && revisions.first { $0.id == card.id }?.seen != card.rev
    }

    func title(of id: String) -> String? {
        revisions.first { $0.id == id }?.title
    }

    mutating func update(_ active: [PinnedCard], autoOpen: Bool) {
        let newestFirst = active.sorted { ($0.created, $0.id) > ($1.created, $1.id) }.prefix(Self.revisionLimit)
        let known = Dictionary(revisions.map { ($0.id, $0) }, uniquingKeysWith: { first, _ in first })
        if autoOpen, let newest = newestFirst.first(where: { known[$0.id] == nil }) {
            openID = newest.id
        }
        let ids = Set(active.map(\.id))
        let current = newestFirst.map { card in
            Revision(id: card.id, title: card.title, seen: card.id == openID ? card.rev : known[card.id]?.seen)
        }
        revisions = Array((current + revisions.filter { !ids.contains($0.id) }).prefix(Self.revisionLimit))
    }

    mutating func open(_ card: PinnedCard) {
        openID = card.id
        revisions.removeAll { $0.id == card.id }
        revisions.insert(Revision(id: card.id, title: card.title, seen: card.rev), at: 0)
        if revisions.count > Self.revisionLimit { revisions.removeLast() }
    }

    mutating func fold() { openID = nil }
}

/// The most recently changed chat presentations, shared by windows on this device.
@MainActor
@Observable
final class CardsShownStore {
    struct Chat: Codable, Equatable {
        let instance: String
        let id: String
    }

    private struct Entry: Codable {
        let chat: Chat
        let shown: CardsShown
    }

    static let shared = CardsShownStore()
    private static let key = "cards.shown"
    private static let chatLimit = 128
    private let defaults: UserDefaults
    private var entries: [Entry]

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
        let stored = defaults.data(forKey: Self.key).flatMap { try? JSONDecoder().decode([Entry].self, from: $0) }
        entries = Array((stored ?? []).prefix(Self.chatLimit))
    }

    func shown(in chat: Chat) -> CardsShown {
        entries.first { $0.chat == chat }?.shown ?? CardsShown()
    }

    func change(in chat: Chat, _ change: (inout CardsShown) -> Void) {
        let before = shown(in: chat)
        var after = before
        change(&after)
        guard after != before else { return }
        entries.removeAll { $0.chat == chat }
        entries.insert(Entry(chat: chat, shown: after), at: 0)
        if entries.count > Self.chatLimit { entries.removeLast() }
        defaults.set(try? JSONEncoder().encode(entries), forKey: Self.key)
    }
}
