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

struct ArtifactPDFTests {
    @MainActor @Test func downloadPDFIsOffWherePrintIsAndSaysWhyWithNoPage() async throws {
        let deck = DeckHost()
        let saver = DocumentSaver()
        deck.setMode(.present)
        deck.downloadPDF(saver)
        #expect(!deck.makingPDF)
        deck.setMode(.edit)
        // No web view has registered as the printer: the operator is told, and nothing is saved.
        deck.downloadPDF(saver)
        #expect(deck.makingPDF)
        for _ in 0..<100 where deck.makingPDF { try await Task.sleep(for: .milliseconds(10)) }
        #expect(!deck.makingPDF)
        #expect(saver.file == nil)
        #expect(saver.problem?.contains("PDF") == true)
    }
}
