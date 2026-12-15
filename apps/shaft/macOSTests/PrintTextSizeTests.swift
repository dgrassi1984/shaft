import Foundation
import Testing

@MainActor
struct PrintTextSizeTests {
    private func reading(_ value: Any?) -> Double {
        let defaults = UserDefaults.standard
        let saved = defaults.object(forKey: PrintTextSize.storageKey)
        defer { defaults.set(saved, forKey: PrintTextSize.storageKey) }
        defaults.set(value, forKey: PrintTextSize.storageKey)
        return PrintTextSize.current
    }

    @Test func unsetIsTheWrittenSize() {
        #expect(reading(nil) == 1)
    }

    /// Regression: a size stored as text (`-print.textSize 0.5` at launch, as `@AppStorage` also accepts) was read as
    /// 100% because `current` cast the stored object to Double, so the PDF kept its size whatever the picker said.
    @Test func aSizeStoredAsTextCounts() {
        #expect(reading("0.5") == 0.5)
        #expect(reading(1.5) == 1.5)
    }

    @Test func offStepValuesSnapToTheNearestStep() {
        #expect(reading(0.52) == 0.5)
        #expect(reading(9.0) == 2)
        #expect(PrintTextSize.percent(1.15) == "115%")
    }

    /// The print zoom is a print-media rule (the page on screen never changes) and taking it away removes the sheet.
    @Test func printZoomIsPrintMediaOnly() {
        let on = ArtifactWebView.Coordinator.printZoom(0.7)
        #expect(on.contains("@media print { html { zoom: 0.7 !important } }"))
        #expect(on.contains("if (false)"))
        let off = ArtifactWebView.Coordinator.printZoom(nil)
        #expect(off.contains("if (true)"))
        #expect(!off.contains("@media print"))
    }
}
