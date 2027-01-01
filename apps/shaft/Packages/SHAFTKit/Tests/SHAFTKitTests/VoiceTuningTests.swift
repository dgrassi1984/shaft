import Foundation
import Testing
@testable import SHAFTKit

struct VoiceTuningTests {
    /// Bug (in the car, 2026-12-02): the 0.8 s end-of-turn wait cut turns off. A device that saved its settings
    /// before then holds 0.8 only because the form saved every field: it takes the longer default.
    @Test func anOldSaveStillOnTheOldDefaultWaitTakesTheNewDefault() throws {
        let old = Data(#"{"endpointS":0.8,"bargeWords":2,"fillerS":3,"workingSound":false,"workingVolume":0.5,"workingGraceS":0.6}"#.utf8)
        let tuning = try VoiceTuning.saved(old)
        #expect(tuning.endpointS == VoiceTuning().endpointS)
        #expect(tuning.endpointS > VoiceTuning.oldDefaultEndpointS)
        #expect(tuning.autoSend)
        #expect(tuning.idleS == 60)
        #expect(!tuning.workingSound && tuning.workingVolume == 0.5)          // what was chosen stays
    }

    @Test func aWaitChosenOnPurposeStays() throws {
        let chosenBefore = Data(#"{"endpointS":1.2}"#.utf8)
        #expect(try VoiceTuning.saved(chosenBefore).endpointS == 1.2)
        let chosenSince = Data(#"{"endpointS":0.8,"autoSend":false}"#.utf8)            // 0.8 chosen with the new build
        let tuning = try VoiceTuning.saved(chosenSince)
        #expect(tuning.endpointS == 0.8 && !tuning.autoSend)
    }

    @Test func aRoundTripKeepsEveryField() throws {
        let tuning = VoiceTuning(endpointS: 2.1, autoSend: false, workingSound: false)
        #expect(try VoiceTuning.saved(JSONEncoder().encode(tuning)) == tuning)
    }

    @Test func neverSurvivesSavingAndLoading() throws {
        let tuning = VoiceTuning(idleS: 0)
        #expect(try VoiceTuning.saved(JSONEncoder().encode(tuning)).idleS == 0)
    }
}
