import Foundation
import Testing

@MainActor struct ArtifactZoomTests {
    private let page = ArtifactZoom.Page(instance: "tundra", slug: "chart")

    @Test func eachPageKeepsItsOwnZoom() {
        let name = "artifact-zoom-\(UUID())"
        let defaults = UserDefaults(suiteName: name)!
        defer { defaults.removePersistentDomain(forName: name) }
        let zoom = ArtifactZoom(defaults: defaults)
        zoom.step(page, larger: true)
        zoom.step(page, larger: true)
        #expect(zoom.factor(page) == 1.25)
        #expect(zoom.factor(.init(instance: "tundra", slug: "other")) == 1)
        #expect(ArtifactZoom(defaults: defaults).factor(page) == 1.25)
        zoom.reset(page)
        #expect(ArtifactZoom(defaults: defaults).factor(page) == 1)
    }

    @Test func stepsStopAtBothEnds() {
        let name = "artifact-zoom-\(UUID())"
        let defaults = UserDefaults(suiteName: name)!
        defer { defaults.removePersistentDomain(forName: name) }
        let zoom = ArtifactZoom(defaults: defaults)
        for _ in 0..<20 { zoom.step(page, larger: true) }
        #expect(zoom.factor(page) == ArtifactZoom.steps.last)
        #expect(ArtifactZoom.next(zoom.factor(page), larger: true) == nil)
        for _ in 0..<20 { zoom.step(page, larger: false) }
        #expect(zoom.factor(page) == ArtifactZoom.steps.first)
        #expect(ArtifactZoom.next(zoom.factor(page), larger: false) == nil)
    }

    @Test func theReadingSizeMultipliesThePagesOwnZoom() {
        #expect(abs(ArtifactZoom.pageZoom(reading: 1.4, factor: 1.25) - 1.75) < 0.001)
        #expect(ArtifactZoom.pageZoom(reading: 3.2, factor: 2) == 4)
    }
}
