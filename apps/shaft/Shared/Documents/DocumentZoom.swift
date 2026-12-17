import SwiftUI

/// A document pop out's zoom: its text, headings, code and column all grow or shrink together, over the reading size
/// Settings → Appearance picks. One choice for every pop out, kept between launches.
enum DocumentZoom {
    static let storageKey = "documents.zoom"
    static let steps: [Double] = [0.75, 0.85, 1, 1.15, 1.3, 1.5, 1.75, 2]

    /// A stored value that is not a step (an older build, a hand edit) is read as the nearest one.
    static func stepped(_ value: Double) -> Double {
        steps.min { abs($0 - value) < abs($1 - value) } ?? 1
    }

    static func larger(_ value: Double) -> Double {
        steps.first { $0 > stepped(value) + 0.001 } ?? steps.last!
    }

    static func smaller(_ value: Double) -> Double {
        steps.last { $0 < stepped(value) - 0.001 } ?? steps.first!
    }

    static func percent(_ value: Double) -> String { "\(Int((stepped(value) * 100).rounded()))%" }
}

extension EnvironmentValues {
    /// The zoom of the document page below: 1 everywhere but a pop out.
    @Entry var documentZoom: CGFloat = 1
}

/// A− 100% A+ in a pop out's toolbar, with ⌘− ⌘0 ⌘+ (and ⌘=, where + needs Shift) while its window is in front.
struct DocumentZoomControls: View {
    @AppStorage(DocumentZoom.storageKey) private var zoom = 1.0

    var body: some View {
        ControlGroup {
            Button { zoom = DocumentZoom.smaller(zoom) } label: { Label("Smaller Text", systemImage: "textformat.size.smaller") }
                .keyboardShortcut("-", modifiers: .command)
                .disabled(DocumentZoom.stepped(zoom) <= DocumentZoom.steps.first!)
                .help("Smaller Text (⌘−)")
            Button { zoom = 1 } label: { Text(DocumentZoom.percent(zoom)).monospacedDigit() }
                .keyboardShortcut("0", modifiers: .command)
                .accessibilityLabel("Actual Size, now \(DocumentZoom.percent(zoom))")
                .help("Actual Size (⌘0)")
            Button { zoom = DocumentZoom.larger(zoom) } label: { Label("Larger Text", systemImage: "textformat.size.larger") }
                .keyboardShortcut("+", modifiers: .command)
                .disabled(DocumentZoom.stepped(zoom) >= DocumentZoom.steps.last!)
                .help("Larger Text (⌘+)")
        }
        .background {
            // ⌘= is what ⌘+ is on keyboards where + takes Shift.
            Button("") { zoom = DocumentZoom.larger(zoom) }
                .keyboardShortcut("=", modifiers: .command)
                .hidden()
        }
    }
}

#if os(iOS)
/// Zoom actions in the document menu when its toolbar is narrow.
struct DocumentZoomMenuItems: View {
    @AppStorage(DocumentZoom.storageKey) private var zoom = 1.0

    var body: some View {
        Button { zoom = DocumentZoom.smaller(zoom) } label: { Label("Smaller Text", systemImage: "textformat.size.smaller") }
            .disabled(DocumentZoom.stepped(zoom) <= DocumentZoom.steps.first!)
        Button("Actual Size (\(DocumentZoom.percent(zoom)))") { zoom = 1 }
        Button { zoom = DocumentZoom.larger(zoom) } label: { Label("Larger Text", systemImage: "textformat.size.larger") }
            .disabled(DocumentZoom.stepped(zoom) >= DocumentZoom.steps.last!)
    }
}
#endif

/// The pop out's zoom, read by its page: the environment the text views below draw at, and a pinch on iPhone and iPad.
struct DocumentZoomed: ViewModifier {
    let on: Bool
    @AppStorage(DocumentZoom.storageKey) private var zoom = 1.0

    func body(content: Content) -> some View {
        content
            .environment(\.documentZoom, on ? CGFloat(DocumentZoom.stepped(zoom)) : 1)
            #if os(iOS)
            .simultaneousGesture(MagnifyGesture().onEnded { value in
                guard on else { return }
                zoom = DocumentZoom.stepped(DocumentZoom.stepped(zoom) * value.magnification)
            })
            #endif
    }
}
