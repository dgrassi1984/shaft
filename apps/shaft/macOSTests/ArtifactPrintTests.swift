import Testing

struct ArtifactPrintTests {
    @MainActor @Test func onlyEditorAndGridModesOfferPrinting() {
        let deck = DeckHost()
        #expect(deck.canPrint)
        deck.setMode(.grid)
        #expect(deck.canPrint)
        deck.setMode(.present)
        #expect(!deck.canPrint)
        deck.setMode(.presenter)
        #expect(!deck.canPrint)
        deck.setMode(.edit)
        #expect(deck.canPrint)
    }
}
