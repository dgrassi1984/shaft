import Foundation
import Testing
@testable import SHAFTKit

struct ReadStateTests {
    @Test func nothingIsEmptyBeforeTheServerAnswers() {
        var state = ReadState()
        #expect(state.isPending(hasRows: false) && !state.isEmpty(hasRows: false))
        #expect(state.isUpdating(hasRows: true))
        state.fail(CancellationError())
        #expect(state == ReadState())
        state.succeed()
        #expect(state.isEmpty(hasRows: false) && !state.isPending(hasRows: false) && !state.isUpdating(hasRows: true))
    }

    @Test func aFailureIsNeverEmptyAndEndsWithASuccess() {
        var state = ReadState()
        state.succeed()
        state.fail("The server is away.")
        #expect(!state.isEmpty(hasRows: false) && !state.isPending(hasRows: false))
        #expect(state.failure == "The server is away.")
        state.succeed()
        #expect(state.confirmed)
        state.reset()
        #expect(state.isPending(hasRows: false))
    }

    @Test func severalReadsAreConfirmedTogether() {
        var good = ReadState(), bad = ReadState()
        good.succeed()
        #expect(!ReadState.all([good, ReadState()]).confirmed)
        #expect(ReadState.all([good, good]).confirmed)
        bad.fail("Away.")
        #expect(ReadState.all([good, bad, bad]).failure == "Away.")
    }
}
