import Testing
@testable import SHAFTKit

struct CoworkTalkKeyTests {
    @Test func longHoldFinishesOnRelease() {
        var key = CoworkTalkKey()
        #expect(key.press(at: 1) == .begin)
        #expect(key.release(at: 2) == .finish)
        #expect(!key.latched)
    }

    @Test func tapLatchesAndNextPressFinishes() {
        var key = CoworkTalkKey()
        #expect(key.press(at: 1) == .begin)
        #expect(key.release(at: 1.1) == .latch)
        #expect(key.latched)
        #expect(key.press(at: 2) == .finish)
        #expect(!key.latched)
        #expect(key.release(at: 2.1) == nil)
    }

    @Test func thresholdCountsAsHold() {
        var key = CoworkTalkKey()
        let start = 10.0
        #expect(key.press(at: start) == .begin)
        #expect(key.release(at: start + CoworkTalkKey.tapThreshold) == .finish)
        #expect(!key.latched)
    }

    @Test func strayReleaseDoesNothing() {
        var key = CoworkTalkKey()
        #expect(key.release(at: 1) == nil)
    }

    @Test func resetClearsLatch() {
        var key = CoworkTalkKey()
        #expect(key.press(at: 1) == .begin)
        #expect(key.release(at: 1.1) == .latch)
        key.reset()
        #expect(!key.latched)
        #expect(key.press(at: 2) == .begin)
        key.reset()
        #expect(key.release(at: 2.1) == nil)
    }

    @Test func tapLatchesAgainAfterCompletedCycle() {
        var key = CoworkTalkKey()
        #expect(key.press(at: 1) == .begin)
        #expect(key.release(at: 1.1) == .latch)
        #expect(key.press(at: 2) == .finish)
        #expect(key.release(at: 2.1) == nil)
        #expect(key.press(at: 3) == .begin)
        #expect(key.release(at: 3.1) == .latch)
        #expect(key.latched)
    }
}
