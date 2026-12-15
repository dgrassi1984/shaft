import SwiftUI

/// The size of the text on paper: what Print… and Download PDF lay a document or a page out at, as the zoom does on
/// screen. One setting on this device for documents and pages alike, kept between prints; 100% is the size the page
/// was written at. A deck fits its slides to the page and ignores it.
enum PrintTextSize {
    static let storageKey = "print.textSize"
    static let steps: [Double] = [0.5, 0.6, 0.7, 0.8, 0.9, 1, 1.15, 1.3, 1.5, 1.75, 2]

    /// A stored value that is not a step (an older build, a hand edit) is read as the nearest one.
    static func stepped(_ value: Double) -> Double {
        steps.min { abs($0 - value) < abs($1 - value) } ?? 1
    }

    /// The size the next print is laid out at.
    /// Read as `@AppStorage` reads it (`double(forKey:)`), so a value given as text (`-print.textSize 0.8` at launch)
    /// counts too.
    static var current: Double {
        let defaults = UserDefaults.standard
        return defaults.object(forKey: storageKey) == nil ? 1 : stepped(defaults.double(forKey: storageKey))
    }

    static func percent(_ value: Double) -> String { "\(Int((stepped(value) * 100).rounded()))%" }
}

/// Print Text Size ▸ 50% … 200%, beside Print… and Download PDF in a document's or a page's menu.
struct PrintTextSizePicker: View {
    @AppStorage(PrintTextSize.storageKey) private var size = 1.0

    var body: some View {
        Picker(selection: Binding(get: { PrintTextSize.stepped(size) }, set: { size = $0 })) {
            ForEach(PrintTextSize.steps, id: \.self) { step in
                Text(PrintTextSize.percent(step)).monospacedDigit().tag(step)
            }
        } label: {
            Label {
                Text("Print Text Size: \(PrintTextSize.percent(size))", tableName: "Deck")
            } icon: {
                Image(systemName: "textformat.size")
            }
        }
        .pickerStyle(.menu)
    }
}
