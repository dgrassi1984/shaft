import XCTest

/// The meeting microphone choice: a connected choice is used as is, a missing one falls back to the system default
/// and says so (never silently), and the menu keeps showing a missing choice so the operator sees what is chosen.
final class MeetingMicrophonesTests: XCTestCase {
    private let builtIn = MeetingMicrophone(uid: "BuiltInMicrophoneDevice", name: "MacBook Pro Microphone")
    private let usb = MeetingMicrophone(uid: "AppleUSBAudioEngine:Shure:MV7:1", name: "Shure MV7")

    func testARecordingFromTheChoiceSaysNothing() {
        XCTAssertNil(MeetingMicrophones.notice(saved: nil, savedName: nil, connected: false, recordingFrom: builtIn))
        XCTAssertNil(MeetingMicrophones.notice(saved: usb.uid, savedName: usb.name, connected: true, recordingFrom: usb))
    }

    func testAChoiceNotUsedNamesTheMicrophoneThatIs() {
        XCTAssertEqual(MeetingMicrophones.notice(saved: usb.uid, savedName: usb.name, connected: false, recordingFrom: builtIn),
                       "“Shure MV7” is not connected: recording from “MacBook Pro Microphone”.")
        XCTAssertEqual(MeetingMicrophones.notice(saved: usb.uid, savedName: usb.name, connected: true, recordingFrom: builtIn),
                       "“Shure MV7” could not be started: recording from “MacBook Pro Microphone”.")
    }

    func testMenuKeepsAMissingChoiceMarked() {
        XCTAssertEqual(MeetingMicrophones.menuEntries(saved: usb.uid, savedName: usb.name, available: [builtIn, usb]),
                       [builtIn, usb])
        let entries = MeetingMicrophones.menuEntries(saved: usb.uid, savedName: usb.name, available: [builtIn])
        XCTAssertEqual(entries.map(\.uid), [builtIn.uid, usb.uid])
        XCTAssertEqual(entries.last?.name, "Shure MV7 (not connected)")
        XCTAssertEqual(MeetingMicrophones.menuEntries(saved: nil, savedName: nil, available: [builtIn]), [builtIn])
    }

    /// On this Mac: every listed input resolves back to a device, and SHAFT's own aggregates are never offered.
    func testConnectedInputsResolveToDevices() {
        let mics = MeetingMicrophones.connected()
        for mic in mics {
            XCTAssertFalse(mic.uid.hasPrefix(MeetingMicrophones.aggregatePrefix))
            XCTAssertNotNil(MeetingMicrophones.device(uid: mic.uid), mic.name)
        }
        XCTAssertNil(MeetingMicrophones.device(uid: "no-such-device-\(UUID().uuidString)"))
    }
}

/// Review 2026-12-30: choosing a microphone while nothing was recorded took the "paused" window away for good.
final class MeetingMicrophoneAlertsTests: XCTestCase {
    private var alerts = MeetingMicrophoneAlerts()

    func testAChoiceDoesNotHideAPausedRecording() {
        alerts.pause("no microphone")
        alerts.chosen()
        XCTAssertEqual(alerts.shown, .paused("no microphone"))
    }

    func testAChangeMadeWhilePausedIsToldWhenAudioArrives() {
        alerts.pause("no microphone")
        alerts.switched(to: "Built-in", why: "AirPods disconnected.")
        XCTAssertEqual(alerts.shown, .paused("no microphone"))
        alerts.pause(nil)
        XCTAssertEqual(alerts.shown, .switched(to: "Built-in", why: "AirPods disconnected."))
    }

    /// Review 2026-12-30: "the recording goes on" took the place of "paused" while nothing was recorded.
    func testARefusalIsSaidWithThePauseNotInsteadOfIt() {
        alerts.pause("Nothing is being recorded.")
        alerts.refuse("USB did not start.")
        XCTAssertEqual(alerts.shown, .paused("USB did not start. Nothing is being recorded."))
        XCTAssertTrue(alerts.dismiss(), "still paused: to be said again")
        alerts.remind()
        XCTAssertEqual(alerts.shown, .paused("Nothing is being recorded."))
        alerts.refuse("USB did not start.")
        alerts.refuse(nil)
        XCTAssertEqual(alerts.shown, .paused("Nothing is being recorded."))
        alerts.refuse("USB did not start.")
        alerts.pause(nil)
        XCTAssertEqual(alerts.shown, .refused("USB did not start."))
    }

    func testARefusalSurvivesTheChangeThatFollowsIt() {
        alerts.refuse("USB did not start")
        alerts.chosen()
        XCTAssertEqual(alerts.shown, .refused("USB did not start"))
    }

    func testNothingIsSaidAgainOnceItRecords() {
        alerts.silent("AirPods")
        XCTAssertFalse(alerts.dismiss())
        alerts.remind()
        XCTAssertNil(alerts.shown)
        alerts.pause("no microphone")
        alerts.pause(nil)
        alerts.remind()
        XCTAssertNil(alerts.shown)
    }
}
