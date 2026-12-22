import Foundation
import Testing
import UserNotifications
@testable import SHAFTKit

struct MeetingEndTests {
    private static let start = Date(timeIntervalSince1970: 1_800_000_000)
    private static let zoom = CallAudio(name: "Zoom", hold: 5, input: true, output: true)

    private static func call(_ input: Bool, _ output: Bool, name: String = "Zoom", hold: TimeInterval = 5) -> CallAudio {
        CallAudio(name: name, hold: hold, input: input, output: output)
    }

    /// Drives one recording a sample a second.
    private struct Run {
        var watch = MeetingEndWatch(started: MeetingEndTests.start)
        var rules = MeetingEndRules(asksOnSilence: false, longest: nil)
        var now = MeetingEndTests.start
        /// Every question that appeared, by kind, and when.
        var asked: [(kind: String, at: TimeInterval)] = []

        var elapsed: TimeInterval { now.timeIntervalSince(MeetingEndTests.start) }

        /// Samples for `seconds`; stops early and says why when the watch does.
        @discardableResult
        mutating func go(_ seconds: Int, _ calls: [CallAudio]? = [], other: Bool = false,
                         level: (Int) -> Float? = { _ in nil }) -> MeetingEndReason? {
            for second in 0..<seconds {
                now += 1
                let before = watch.question?.kind
                if let reason = watch.sample(level: level(second), calls: calls, otherMicrophoneUser: other,
                                             rules: rules, at: now) { return reason }
                if let kind = watch.question?.kind, kind != before { asked.append((kind, elapsed)) }
            }
            return nil
        }
    }

    /// Speech as a level meter samples it: loud and quiet by turns.
    private static func speech(_ second: Int) -> Float { [-62, -38, -45, -58, -35][second % 5] }
    /// An empty room: the noise floor, within a few decibels.
    private static func room(_ second: Int) -> Float { [-61, -60, -62, -59][second % 4] }

    // MARK: The call

    @Test func aClosedCallIsSaidThenStopsTheRecording() {
        var run = Run()
        #expect(run.go(60, [Self.zoom]) == nil)
        #expect(run.go(10, [Self.call(false, false)]) == nil)
        #expect(run.watch.question == nil)
        #expect(run.go(200, [Self.call(false, false)]) == .callEnded)
        #expect(run.asked.map(\.kind) == ["callEnded"])
        // Ten seconds gone, then the whole minute on screen.
        #expect(run.elapsed == 60 + 1 + 70)
    }

    /// The app quit, so Core Audio no longer lists it.
    @Test func aCallAppThatQuitClosedTheCallToo() {
        var run = Run()
        run.go(60, [Self.zoom])
        #expect(run.go(100, []) == .callEnded)
    }

    @Test func aDroppedConnectionThatComesBackKeepsRecording() {
        var run = Run()
        run.go(60, [Self.zoom])
        #expect(run.go(65, [Self.call(false, false)]) == nil)
        #expect(run.watch.question?.kind == "callEnded")
        #expect(run.go(1, [Self.zoom]) == nil)
        #expect(run.watch.question == nil)
        #expect(run.go(3600, [Self.zoom]) == nil)
        // The next drop has its own whole wait.
        #expect(run.go(65, [Self.call(false, false)]) == nil)
    }

    /// Some apps let go of the microphone while muted: the call still plays, so nothing stops, and it is asked once.
    @Test func aMutedCallIsNeverStoppedAndIsAskedAboutOnce() {
        var run = Run()
        run.go(60, [Self.zoom])
        #expect(run.go(7200, [Self.call(false, true)]) == nil)
        #expect(run.asked.map(\.kind) == ["callMaybeEnded"])
        run.watch.keep()
        #expect(run.go(3600, [Self.call(false, true)]) == nil)
        run.go(60, [Self.zoom])
        #expect(run.go(3600, [Self.call(false, true)]) == nil)
        #expect(run.asked.count == 1)
        // And its real end still stops it.
        #expect(run.go(100, [Self.call(false, false)]) == .callEnded)
    }

    @Test func aCallMovedToAnotherAppIsNotOver() {
        var run = Run()
        run.go(60, [Self.zoom])
        #expect(run.go(600, [Self.call(true, true, name: "Chrome", hold: 30)]) == nil)
        #expect(run.asked.isEmpty)
        #expect(run.go(100, []) == .callEnded)
        // To an app SHAFT does not know: another holder of the microphone.
        var unknown = Run()
        unknown.go(60, [Self.zoom])
        #expect(unknown.go(3600, [], other: true) == nil)
        #expect(unknown.asked.map(\.kind) == ["callMaybeEnded"])
    }

    @Test func aRecordingWithNoCallIsNotStoppedByOne() {
        var run = Run()
        #expect(run.go(3600, []) == nil)
        // A browser that took the microphone for a moment (dictation, a search) is no call.
        run.go(20, [Self.call(true, false, name: "Chrome", hold: 30)])
        #expect(run.go(3600, [Self.call(false, false, name: "Chrome", hold: 30)]) == nil)
        #expect(run.asked.isEmpty)
    }

    @Test func keepingARecordingAfterItsCallFollowsTheNextCall() {
        var run = Run()
        run.go(60, [Self.zoom])
        run.go(30, [Self.call(false, false)])
        run.watch.keep()
        #expect(run.watch.question == nil)
        #expect(run.go(3600, [Self.call(false, false)]) == nil)
        run.go(60, [Self.zoom])
        #expect(run.go(100, [Self.call(false, false)]) == .callEnded)
    }

    @Test func aMacThatSleptGivesTheCallItsWholeWaitAgain() {
        var run = Run()
        run.go(60, [Self.zoom])
        run.go(40, [Self.call(false, false)])
        run.now += 3600
        #expect(run.go(1, [Self.call(false, false)]) == nil)
        #expect(run.watch.question == nil)
        #expect(run.go(69, [Self.call(false, false)]) == nil)
        #expect(run.go(5, [Self.call(false, false)]) == .callEnded)
    }

    @Test func switchedOffItFollowsNoCall() {
        var run = Run()
        run.rules.stopsWhenCallEnds = false
        run.go(60, [Self.zoom])
        #expect(run.go(3600, []) == nil)
        #expect(run.asked.isEmpty)
    }

    /// Core Audio failing to answer once looked like a call that closed (review 2026-12-22).
    @Test func notKnowingIsNeverACallThatClosed() {
        var run = Run()
        run.go(60, [Self.zoom])
        #expect(run.go(3600, nil) == nil)
        #expect(run.asked.isEmpty)
        // One failed read at the end of the countdown starts it again.
        #expect(run.go(70, []) == nil)
        #expect(run.go(1, nil) == nil)
        #expect(run.watch.question == nil)
        #expect(run.go(70, []) == nil)
        #expect(run.go(1, []) == .callEnded)
    }

    /// The call went on in a browser that then muted itself: it held the microphone for less than a call's time, and
    /// its sound was not looked at (review 2026-12-22).
    @Test func aCallMovedForAMomentToAnotherAppIsHeardThere() {
        var run = Run()
        run.go(60, [Self.zoom])
        run.go(20, [Self.call(true, true, name: "Chrome", hold: 30)])
        #expect(run.go(3600, [Self.call(false, true, name: "Chrome", hold: 30)]) == nil)
        #expect(run.asked.map(\.kind) == ["callMaybeEnded"])
    }

    /// Both on the microphone at the very second the first counts as a call: the second is where it went on.
    @Test func aCallHandedOverAsItIsRecognisedIsHeardThere() {
        var run = Run()
        run.go(5, [Self.zoom])
        run.go(1, [Self.call(true, true, name: "Chrome", hold: 30), Self.zoom])
        #expect(run.go(3600, [Self.call(false, true, name: "Chrome", hold: 30)]) == nil)
        #expect(run.asked.map(\.kind) == ["callMaybeEnded"])
    }

    @Test func switchedOffAndOnAgainGivesTheWholeWait() {
        var run = Run()
        run.go(60, [Self.zoom])
        run.go(20, [])
        run.rules.stopsWhenCallEnds = false
        run.go(80, nil)
        run.rules.stopsWhenCallEnds = true
        #expect(run.go(70, []) == nil)
        #expect(run.go(1, []) == .callEnded)
    }

    @Test func aShortSleepStartsTheCountdownAgain() {
        var run = Run()
        run.go(60, [Self.zoom])
        run.go(46, [])
        run.now += 25
        #expect(run.go(70, []) == nil)
        #expect(run.go(1, []) == .callEnded)
    }

    @Test func soundThatComesAndGoesDoesNotFlickerTheQuestion() {
        var run = Run()
        run.go(60, [Self.zoom])
        run.go(130, [Self.call(false, true)])
        for _ in 0..<300 {
            #expect(run.go(1, []) == nil)
            #expect(run.go(1, [Self.call(false, true)]) == nil)
        }
        #expect(run.asked.map(\.kind) == ["callMaybeEnded"])
    }

    // MARK: Silence

    @Test func tenMinutesOfAnEmptyRoomAskAndNeverStop() {
        var run = Run()
        run.rules.asksOnSilence = true
        run.go(1800, level: Self.speech)
        #expect(run.asked.isEmpty)
        #expect(run.go(7200, level: Self.room) == nil)
        #expect(run.asked.map(\.kind) == ["silence"])
        #expect(run.watch.question == .silence)      // no flicker while it lasts
        run.go(120, level: Self.speech)
        #expect(run.watch.question == nil)
    }

    @Test func aQuestionAnsweredIsAskedAgainOnlyAfterSoundAndSilenceAgain() {
        var run = Run()
        run.rules.asksOnSilence = true
        run.go(900, level: Self.room)
        run.watch.keep()
        run.go(7200, level: Self.room)
        #expect(run.asked.count == 1)
        run.go(600, level: Self.speech)
        run.go(1300, level: Self.room)
        #expect(run.asked.count == 2)
    }

    /// A quiet, distant voice counts as much as a loud one: it is the difference from its own pauses that tells.
    @Test func aFaintVoiceIsNotSilence() {
        var run = Run()
        run.rules.asksOnSilence = true
        run.go(3600) { Self.speech($0) - 20 }
        #expect(run.asked.isEmpty)
    }

    @Test func pausedOrUnheardAudioIsNotJudged() {
        var run = Run()
        run.rules.asksOnSilence = true
        run.go(3600) { _ in nil }
        run.go(500, level: Self.room)
        run.go(5) { _ in nil }
        run.go(590, level: Self.room)
        #expect(run.asked.isEmpty)
    }

    // MARK: The longest recording

    @Test func theLongestRecordingIsSaidTenMinutesBeforeAndThenStops() {
        var run = Run()
        run.rules.longest = 3600
        #expect(run.go(4000) == .longest)
        #expect(run.asked.map(\.kind) == ["longest"])
        #expect(run.asked[0].at == 3000)
        #expect(run.elapsed == 3600)
    }

    @Test func continuingGivesAnHourMoreEachTime() {
        var run = Run()
        run.rules.longest = 3600
        run.go(3100)
        run.watch.keep()
        #expect(run.go(3500) == nil)
        run.watch.keep()
        #expect(run.go(10_000) == .longest)
        #expect(run.elapsed == 3 * 3600)
        #expect(run.asked.map(\.at) == [3000, 6600, 10_200])
    }

    /// The limit passed while the Mac slept, or was lowered in Settings: never a stop without its ten minutes.
    @Test func aLimitAlreadyPassedStillGivesItsNotice() {
        var slept = Run()
        slept.rules.longest = 3600
        slept.go(3300)
        slept.now += 7200
        #expect(slept.go(599) == nil)
        #expect(slept.watch.question?.kind == "longest")
        #expect(slept.go(5) == .longest)

        var lowered = Run()
        lowered.go(5000)
        lowered.rules.longest = 3600
        #expect(lowered.go(600) == nil)
        #expect(lowered.go(5) == .longest)
    }

    @Test func theSoonerStopIsTheOneShown() {
        var run = Run()
        run.rules.longest = 3600
        run.go(3300, [Self.zoom])
        #expect(run.watch.question?.kind == "longest")
        run.go(20, [])
        #expect(run.watch.question?.kind == "callEnded")
        #expect(run.go(100, []) == .callEnded)
    }

    /// One countdown hides behind the other: answering the one shown never leaves seconds for the one behind it.
    @Test func aCountdownBehindTheOneAnsweredStartsAgain() {
        var run = Run()
        run.rules.longest = 3600
        run.go(3530, [Self.zoom])
        run.go(69, [])
        #expect(run.watch.question?.kind == "longest")
        run.watch.keep()
        #expect(run.go(70, []) == nil)
        #expect(run.go(1, []) == .callEnded)

        var call = Run()
        call.rules.longest = 3600
        call.go(3500, [Self.zoom])
        call.go(65, [])
        #expect(call.watch.question?.kind == "callEnded")
        call.watch.keep()
        #expect(call.go(600, []) == nil)
        #expect(call.go(1, []) == .longest)
    }

    // MARK: Settings

    @Test func theRulesReadTheirSettingsAndDefaults() throws {
        let name = "meeting-end-\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: name))
        defer { defaults.removePersistentDomain(forName: name) }
        #expect(MeetingEndRules(defaults: defaults) == MeetingEndRules(stopsWhenCallEnds: true, asksOnSilence: true,
                                                                       longest: 4 * 3600))
        defaults.set(false, forKey: MeetingEndRules.callEndKey)
        defaults.set(false, forKey: MeetingEndRules.silenceKey)
        defaults.set(0, forKey: MeetingEndRules.longestKey)
        #expect(MeetingEndRules(defaults: defaults) == MeetingEndRules(stopsWhenCallEnds: false, asksOnSilence: false,
                                                                       longest: nil))
    }

    @Test func fixedCategoriesIncludeBothMeetingEndNotifications() throws {
        let categories = QuestionCategoryRegistry.withFixedCategories([])
        let end = try #require(categories.first { $0.identifier == "shaft.meeting.end" })
        let longest = try #require(categories.first { $0.identifier == "shaft.meeting.longest" })
        #expect(end.actions.map(\.identifier) == ["meeting.keep", "meeting.stop"])
        #expect(end.actions.map(\.title) == ["Keep Recording", "Stop Recording"])
        #expect(end.actions.allSatisfy { $0.options.isEmpty })
        #expect(longest.actions.map(\.identifier) == ["meeting.keep", "meeting.stop"])
        #expect(longest.actions.map(\.title) == ["Continue 1 Hour", "Stop Recording"])
        #expect(longest.actions.allSatisfy { $0.options.isEmpty })
        #expect(MeetingEndNotification.action("meeting.keep") == .keep)
        #expect(MeetingEndNotification.action("meeting.stop") == .stop)
        #expect(MeetingEndNotification.action("choice.0") == nil)
        #expect(MeetingEndNotification.category(for: .silence) == "shaft.meeting.end")
        #expect(MeetingEndNotification.category(for: .longest(stopsAt: Self.start)) == "shaft.meeting.longest")
    }

    @Test func sidecarEncodesStoppedByOnlyWhenSet() throws {
        let encoder = JSONEncoder()
        encoder.dateEncodingStrategy = .iso8601
        var sidecar = MeetingSidecar(started: Self.start, mode: "inperson", inputDevice: "Microphone")
        let plain = try #require(JSONSerialization.jsonObject(with: encoder.encode(sidecar)) as? [String: Any])
        #expect(plain["stopped_by"] == nil)
        sidecar.stoppedBy = MeetingEndReason.longest.rawValue
        let data = try encoder.encode(sidecar)
        let automatic = try #require(JSONSerialization.jsonObject(with: data) as? [String: Any])
        #expect(automatic["stopped_by"] as? String == "longest_recording")
        #expect(try MeetingSidecar.decode(data) == sidecar)
    }
}
