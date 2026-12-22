import Testing
@testable import SHAFTKit

struct CoworkMicrophoneUserTests {
    // Regression: com.apple.CoreSpeech falsely paused Co-work and refused the Talk key.
    private static let ignored = [
        "com.apple.CoreSpeech",
        "com.apple.corespeechd",
        "com.apple.corespeechd_system",
        "com.apple.SpeechRecognitionCore.speechrecognitiond",
        "com.apple.accessibility.heard",
    ]

    @Test(arguments: ignored)
    func systemSpeechServicesDoNotCount(bundleID: String) {
        #expect(!CoworkMicrophoneUser.counts(bundleID: bundleID))
        #expect(!CoworkMicrophoneUser.counts(bundleID: bundleID.uppercased()))
    }

    @Test(arguments: [
        "com.apple.FaceTime",
        "com.apple.avconferenced",
        "com.apple.TelephonyUtilities",
        "com.apple.VoiceMemos",
        "com.apple.QuickTimePlayerX",
        "com.apple.replayd",
        "com.apple.WebKit.GPU",
        "us.zoom.xos",
        "com.apple.CoreSpeech.helper",
    ])
    func otherMicrophoneUsersCount(bundleID: String) {
        #expect(CoworkMicrophoneUser.counts(bundleID: bundleID))
    }

    @Test func ignoredProcessDoesNotHideACall() {
        let processes = [(bundleID: "com.apple.CoreSpeech", name: "Siri"),
                         (bundleID: "com.apple.FaceTime", name: "FaceTime")]
        #expect(CoworkMicrophoneUser.first(in: processes, bundleID: { $0.bundleID })?.name == "FaceTime")
    }

    @Test func onlyIgnoredProcessesReturnNil() {
        #expect(CoworkMicrophoneUser.first(in: Self.ignored, bundleID: { $0 }) == nil)
    }

    @Test func processWithoutBundleIDCounts() {
        #expect(CoworkMicrophoneUser.counts(bundleID: nil))
        let processes: [(bundleID: String?, name: String)] = [(nil, "Process 123")]
        #expect(CoworkMicrophoneUser.first(in: processes, bundleID: { $0.bundleID })?.name == "Process 123")
    }
}
