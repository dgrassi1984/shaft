import SwiftUI
import Testing

@testable import SHAFTKit

struct UXControlsTests {
    @Test func plainLiteralKeepsItsCatalogKey() throws {
        let key: LocalizedStringKey = "Cancel"
        let title = try #require(UXTitle(key))
        #expect(title.text == "Cancel")
    }

    @Test func stringInterpolationKeepsOnlyItsPlaceholder() throws {
        let name = "example"
        let key: LocalizedStringKey = "Delete \(name)?"
        let title = try #require(UXTitle(key))
        #expect(title.text == "Delete %@?")
        #expect(!title.text.contains(name))
    }

    @Test func intInterpolationKeepsOnlyItsPlaceholder() throws {
        let count = 42
        let key: LocalizedStringKey = "Delete \(count) items?"
        let title = try #require(UXTitle(key))
        #expect(title.text == "Delete %lld items?")
        #expect(!title.text.contains(String(count)))
    }
}
