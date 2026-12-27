import Foundation
import Testing
@testable import SHAFTKit

struct VoiceCameraZoomTests {
    @Test func ultraWideCameraOpensAtDisplayOne() {
        let zoom = VoiceCameraZoom(available: 1...12, recommended: 1...8, displayMultiplier: 0.5)
        #expect(zoom.initialFactor == 2)
        #expect(zoom.label(for: zoom.initialFactor, locale: Locale(identifier: "en_US")) == "1x")
    }

    @Test func aSecondPinchStartsAtTheCurrentZoom() {
        let zoom = VoiceCameraZoom(available: 1...12, recommended: nil, displayMultiplier: 0.5)
        let first = zoom.pinched(from: zoom.initialFactor, magnification: 2)
        #expect(first == 4)
        #expect(zoom.pinched(from: first, magnification: 1.5) == 6)
    }

    @Test func zoomClampsToTheIntersectionOrAvailableRange() {
        let zoom = VoiceCameraZoom(available: 2...12, recommended: 1...8, displayMultiplier: 1)
        #expect(zoom.initialFactor == 2)
        #expect(zoom.pinched(from: 4, magnification: 0.25) == 2)
        #expect(zoom.pinched(from: 4, magnification: 10) == 8)

        let available = VoiceCameraZoom(available: 1...12, recommended: nil, displayMultiplier: 1)
        #expect(available.pinched(from: 4, magnification: 10) == 12)
    }

    @Test func labelRoundsDisplayZoomToOneDecimalPlace() {
        let zoom = VoiceCameraZoom(available: 1...12, recommended: nil, displayMultiplier: 0.5)
        #expect(zoom.label(for: 4.76, locale: Locale(identifier: "en_US")) == "2.4x")
        #expect(zoom.label(for: 4.76, locale: Locale(identifier: "it_IT")) == "2,4x")
    }

    @Test func unsupportedStoredFlashFallsBackToOff() {
        #expect(VoiceCameraFlash.selected(1, supported: [.off, .auto]) == .off)
        #expect(VoiceCameraFlash.selected(2, supported: [.off, .auto]) == .auto)
        #expect(VoiceCameraFlash.selected(2, supported: []) == .off)
    }
}
