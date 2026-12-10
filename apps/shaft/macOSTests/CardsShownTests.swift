import Foundation
import SHAFTKit
import Testing

@MainActor
struct CardsShownTests {
    private func card(_ id: String, created: Int = 0, rev: Int = 1) throws -> PinnedCard {
        let json = """
        {"id":"\(id)","title":"A card","body":"**Notes**","open":"","rev":\(rev),
         "created":\(created),"updated":\(created),"state":"active"}
        """
        return try JSONDecoder().decode(PinnedCard.self, from: Data(json.utf8))
    }

    @Test func regularWidthOpensOnlyTheNewestFirstSight() throws {
        let older = try card("older", created: 1)
        let newest = try card("newest", created: 2)
        var shown = CardsShown()
        shown.update([newest, older], autoOpen: true)
        #expect(shown.openID == "newest")
        #expect(!shown.hasUpdate(newest))
        #expect(shown.hasUpdate(older))

        shown.fold()
        shown.update([older, newest], autoOpen: true)
        #expect(shown.openID == nil)
        #expect(shown.hasUpdate(older))

        let another = try card("another", created: 3)
        shown.update([another, older, newest], autoOpen: true)
        #expect(shown.openID == "another")
    }

    @Test func compactFirstSightStaysFoldedAndChangedRevisionsNeedOpening() throws {
        let first = try card("notes")
        var shown = CardsShown()
        shown.update([first], autoOpen: false)
        #expect(shown.openID == nil)
        #expect(shown.hasUpdate(first))

        shown.open(first)
        #expect(shown.openID == "notes")
        #expect(!shown.hasUpdate(first))
        shown.fold()

        let edited = try card("notes", rev: 2)
        shown.update([edited], autoOpen: true)
        #expect(shown.openID == nil)
        #expect(shown.hasUpdate(edited))

        shown.open(edited)
        let whileOpen = try card("notes", rev: 3)
        shown.update([whileOpen], autoOpen: true)
        shown.fold()
        #expect(!shown.hasUpdate(whileOpen))
        #expect(shown.openID == nil)
    }

    @Test func selectionsAndRevisionsPersistByInstanceAndChat() throws {
        let suite = UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }

        let one = CardsShownStore.Chat(instance: "example", id: "one")
        let two = CardsShownStore.Chat(instance: "example", id: "two")
        let other = CardsShownStore.Chat(instance: "other", id: "one")
        let first = try card("notes")
        let store = CardsShownStore(defaults: defaults)
        store.change(in: one) { $0.open(first) }
        store.change(in: two) {
            $0.open(first)
            $0.fold()
        }

        let restored = CardsShownStore(defaults: defaults)
        #expect(restored.shown(in: one).openID == "notes")
        #expect(restored.shown(in: two).openID == nil)
        #expect(!restored.shown(in: two).hasUpdate(first))
        #expect(restored.shown(in: two).title(of: "notes") == "A card")
        #expect(restored.shown(in: other).hasUpdate(first))
    }

    @Test func persistedChatsRetainRecentSelectionsAndEvictOldOnes() throws {
        let suite = UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }

        let first = try card("notes")
        let store = CardsShownStore(defaults: defaults)
        for id in 0...200 {
            store.change(in: .init(instance: "example", id: String(id))) { $0.open(first) }
        }

        let restored = CardsShownStore(defaults: defaults)
        #expect(restored.shown(in: .init(instance: "example", id: "200")).openID == "notes")
        #expect(restored.shown(in: .init(instance: "example", id: "0")).openID == nil)
    }
}
