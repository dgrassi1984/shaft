import Foundation
import Observation
import SwiftUI

/// How much larger or smaller each artifact page shows on this device, on top of the text size chosen in Appearance.
/// Slides are not zoomed: they fit their window.
@MainActor
@Observable
final class ArtifactZoom {
    static let shared = ArtifactZoom()
    static let steps: [Double] = [0.5, 0.67, 0.8, 0.9, 1, 1.1, 1.25, 1.5, 1.75, 2]
    private static let storageKey = "artifacts.zoom"

    /// The page the zoom commands act on.
    struct Page: Hashable {
        let instance: String
        let slug: String
        fileprivate var key: String { "\(instance)/\(slug)" }
    }

    private var factors: [String: Double]
    private let defaults: UserDefaults

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
        factors = defaults.dictionary(forKey: Self.storageKey) as? [String: Double] ?? [:]
    }

    func factor(_ page: Page) -> Double { factors[page.key] ?? 1 }

    /// The next step up or down; nil at the end of the steps.
    static func next(_ now: Double, larger: Bool) -> Double? {
        larger ? steps.first { $0 > now + 0.001 } : steps.last { $0 < now - 0.001 }
    }

    func step(_ page: Page, larger: Bool) {
        if let next = Self.next(factor(page), larger: larger) { set(page, next) }
    }

    func reset(_ page: Page) { set(page, 1) }

    private func set(_ page: Page, _ factor: Double) {
        factors[page.key] = factor == 1 ? nil : factor
        defaults.set(factors, forKey: Self.storageKey)
    }

    /// The web view's zoom: the reading size times the page's own, within what a page can still be laid out at.
    static func pageZoom(reading: CGFloat, factor: Double) -> CGFloat {
        min(max(reading * factor, 0.4), 4)
    }
}

struct ArtifactZoomButtons: View {
    let page: ArtifactZoom.Page?
    /// Its zoom now, passed in: menu bar commands are redrawn only when what they are given changes.
    let factor: Double

    var body: some View {
        let zoom = ArtifactZoom.shared
        Button { if let page { zoom.step(page, larger: true) } } label: {
            Label { Text("Zoom In", tableName: "Deck") } icon: { Image(systemName: "plus.magnifyingglass") }
        }
        .keyboardShortcut("+")
        .disabled(page == nil || ArtifactZoom.next(factor, larger: true) == nil)
        Button { if let page { zoom.step(page, larger: false) } } label: {
            Label { Text("Zoom Out", tableName: "Deck") } icon: { Image(systemName: "minus.magnifyingglass") }
        }
        .keyboardShortcut("-")
        .disabled(page == nil || ArtifactZoom.next(factor, larger: false) == nil)
        Button { if let page { zoom.reset(page) } } label: {
            Label { Text("Actual Size", tableName: "Deck") } icon: { Image(systemName: "1.magnifyingglass") }
        }
        .keyboardShortcut("0")
        .disabled(page == nil || factor == 1)
    }
}
