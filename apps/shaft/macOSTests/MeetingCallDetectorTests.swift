import SHAFTKit
import Testing

struct MeetingCallDetectorTests {
    /// Bug: macOS's speech service (com.apple.CoreSpeech) taking input counted as another app in a call, so it paused
    /// Co-work and would keep a recording from noticing that its call had closed.
    @Test func systemSpeechServicesAreNoOtherMicrophoneUser() {
        let audio = MeetingCallDetector.callAudio(of: [("com.apple.CoreSpeech", true, false)])
        #expect(audio.calls.isEmpty)
        #expect(!audio.otherMicrophoneUser)
    }

    @Test(arguments: ["", "com.example.recorder", "com.apple.VoiceMemos"])
    func anyOtherProcessTakingInputIs(bundleID: String) {
        #expect(MeetingCallDetector.callAudio(of: [("com.apple.CoreSpeech", true, false), (bundleID, true, false)]).otherMicrophoneUser)
        #expect(!MeetingCallDetector.callAudio(of: [(bundleID, false, true)]).otherMicrophoneUser)
    }

    @Test func aCallBesideASpeechServiceIsStillACall() {
        let audio = MeetingCallDetector.callAudio(of: [("com.apple.CoreSpeech", true, false), ("us.zoom.xos", true, true)])
        #expect(audio.calls.count == 1)
        #expect(audio.calls.first?.input == true)
        #expect(!audio.otherMicrophoneUser)
    }
}
