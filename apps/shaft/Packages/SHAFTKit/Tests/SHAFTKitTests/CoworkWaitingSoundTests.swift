import Testing
@testable import SHAFTKit

struct CoworkWaitingSoundTests {
    @Test func firstTickCadenceAndExpiry() {
        #expect(CoworkWaitingSound.decide(at: 107, lastWords: [100]).checkAt == 108)
        let first = CoworkWaitingSound.decide(at: 108, lastWords: [100])
        #expect(first.tick)
        #expect(first.checkAt == 112)
        #expect(!CoworkWaitingSound.decide(at: 111, lastWords: [100], lastTick: 108).tick)
        #expect(CoworkWaitingSound.decide(at: 112, lastWords: [100], lastTick: 108).tick)
        #expect(CoworkWaitingSound.decide(at: 190, lastWords: [100]).checkAt == nil)
    }

    @Test func oldestEligibleRequestAndSuppressedTicks() {
        #expect(CoworkWaitingSound.decide(at: 108, lastWords: [107, 100]).tick)
        #expect(!CoworkWaitingSound.decide(at: 108, lastWords: [100], blocked: true).tick)
        #expect(CoworkWaitingSound.decide(at: 109, lastWords: [100]).tick)
        #expect(!CoworkWaitingSound.decide(at: 190, lastWords: [188, 100]).tick)
        #expect(CoworkWaitingSound.decide(at: 196, lastWords: [188]).tick)
        #expect(CoworkWaitingSound.decide(at: 200, lastWords: []).checkAt == nil)
    }
}
