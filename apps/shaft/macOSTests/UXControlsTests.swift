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

    @Test func textLabelKeepsItsCatalogKey() {
        #expect(UXTitle(label: Text("Cycles"))?.text == "Cycles")
    }

    @Test func interpolatedTextLabelKeepsOnlyItsPlaceholder() throws {
        let name = "private argument"
        let title = try #require(UXTitle(label: Text("Settings for \(name)")))
        #expect(title.text == "Settings for %@")
        #expect(!title.text.contains(name))
    }

    @Test func verbatimAndStringLabelsHaveNoCatalogKey() {
        let name = "private argument"
        #expect(UXTitle(label: Text(verbatim: "Cycles")) == nil)
        #expect(UXTitle(label: Text(name)) == nil)
    }

    @Test func iconLabelKeepsItsTitleCatalogKey() {
        #expect(UXTitle(label: SwiftUI.Label("Cycles", systemImage: "x"))?.text == "Cycles")
    }

    @Test func composedViewHasNoCatalogKey() {
        let label = HStack {
            Text("Cycles")
            Image(systemName: "x")
        }
        #expect(UXTitle(label: label) == nil)
    }
}
