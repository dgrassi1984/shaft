import Foundation
import SHAFTKit
import Testing
#if canImport(AppKit)
import AppKit
#endif

struct TabIconTests {
    @Test func paletteHasUniqueSymbolsAndNonemptyLabels() {
        let symbols = TabIcon.groups.flatMap(\.symbols)
        #expect(Set(symbols.map(\.symbol)).count == symbols.count)
        #expect(symbols.allSatisfy { !$0.label.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty })
    }

    @Test func roundTrip() throws {
        for tint in [nil] + TabIcon.Tint.allCases.map(Optional.some) {
            let icon = TabIcon(symbol: "briefcase.fill", tint: tint)
            let data = try JSONEncoder().encode(icon)
            #expect(try JSONDecoder().decode(TabIcon.self, from: data) == icon)
        }
    }

    @Test func unknownTintKeepsSymbol() throws {
        let data = Data(#"{"symbol":"future.symbol","tint":"futureTint"}"#.utf8)
        let icon = try JSONDecoder().decode(TabIcon.self, from: data)
        #expect(icon == TabIcon(symbol: "future.symbol"))
    }

    #if canImport(AppKit)
    @MainActor @Test func paletteSymbolsExist() {
        for item in TabIcon.groups.flatMap(\.symbols) {
            #expect(NSImage(systemSymbolName: item.symbol, accessibilityDescription: nil) != nil, "\(item.symbol)")
        }
    }
    #endif
}
