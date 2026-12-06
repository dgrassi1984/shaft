@testable import SHAFTKit
import Testing

/// Bug 2026-12-06: the iPhone locked itself while dictating.
@MainActor
struct ScreenAwakeTests {
    @Test func appliesOnlyWhenTheAwakeStateChanges() {
        let screen = ScreenAwake()
        var applied: [Bool] = []
        screen.apply = { applied.append($0) }
        #expect(!screen.isHeld)

        screen.hold("dictation")
        #expect(screen.isHeld)
        #expect(applied == [true])

        screen.hold("dictation")
        screen.hold("another reason")
        #expect(applied == [true])

        screen.release("dictation")
        #expect(screen.isHeld)
        #expect(applied == [true])

        screen.release("another reason")
        #expect(!screen.isHeld)
        #expect(applied == [true, false])
    }

    @Test func releasingAnUnknownReasonDoesNothing() {
        let screen = ScreenAwake()
        var applied: [Bool] = []
        screen.apply = { applied.append($0) }

        screen.release("unknown")
        #expect(!screen.isHeld)
        #expect(applied.isEmpty)

        screen.hold("dictation")
        screen.release("unknown")
        #expect(screen.isHeld)
        #expect(applied == [true])
    }
}
