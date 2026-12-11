import Foundation
import SHAFTKit
import Testing

@MainActor
struct ThreadArtifactsTests {
    @Test func selectionsPersistAndClearIndependently() throws {
        let suite = UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }

        let artifacts = ThreadArtifacts(defaults: defaults)
        artifacts.remember("example", .thread("one"), slug: "board")
        artifacts.remember("example", .thread("two"), slug: "plan")
        artifacts.remember("other", .thread("one"), slug: "report")

        let restored = ThreadArtifacts(defaults: defaults)
        #expect(restored.slug("example", .thread("one")) == "board")
        #expect(restored.slug("example", .thread("two")) == "plan")
        #expect(restored.slug("other", .thread("one")) == "report")

        restored.remember("example", .thread("one"), slug: nil)
        let afterClose = ThreadArtifacts(defaults: defaults)
        #expect(afterClose.slug("example", .thread("one")) == nil)
        #expect(afterClose.slug("example", .thread("two")) == "plan")
        #expect(afterClose.slug("other", .thread("one")) == "report")
    }

    @Test func earlierChatsHaveNoSelection() throws {
        let suite = UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }

        let artifacts = ThreadArtifacts(defaults: defaults)
        artifacts.remember("example", .current, slug: "board")
        artifacts.remember("example", .from, slug: "plan")
        artifacts.remember("example", .thread("one"), slug: "report")
        artifacts.remember("example", .earlier("one"), slug: "old")

        let restored = ThreadArtifacts(defaults: defaults)
        #expect(restored.slug("example", .current) == "board")
        #expect(restored.slug("example", .from) == "plan")
        #expect(restored.slug("example", .thread("one")) == "report")
        #expect(restored.slug("example", .earlier("one")) == nil)
    }

    @Test func forgettingAnArtifactClearsEveryMatchingThreadOfThatInstance() throws {
        let suite = UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }

        let artifacts = ThreadArtifacts(defaults: defaults)
        artifacts.remember("example", .current, slug: "board")
        artifacts.remember("example", .thread("one"), slug: "board")
        artifacts.remember("example", .thread("two"), slug: "plan")
        artifacts.remember("other", .current, slug: "board")
        artifacts.forget("example", slug: "board")

        let restored = ThreadArtifacts(defaults: defaults)
        #expect(restored.slug("example", .current) == nil)
        #expect(restored.slug("example", .thread("one")) == nil)
        #expect(restored.slug("example", .thread("two")) == "plan")
        #expect(restored.slug("other", .current) == "board")
    }
}
