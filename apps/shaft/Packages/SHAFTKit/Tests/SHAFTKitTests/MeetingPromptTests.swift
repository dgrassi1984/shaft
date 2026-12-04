import Foundation
import Testing
@testable import SHAFTKit

struct MeetingPromptTests {
    private static let now = SHAFTJSON.parseStamp("2026-12-04T10:00:00+01:00")!

    private static func event(_ key: String, startsIn minutes: Double, lasts: Double = 30) -> UpcomingMeeting {
        let start = now.addingTimeInterval(minutes * 60)
        return UpcomingMeeting(key: key, title: key, start: start, end: start.addingTimeInterval(lasts * 60),
                               account: "work")
    }

    @Test func aCalendarMeetingIsDueFromAMinuteBeforeToTenMinutesAfterItsStart() {
        #expect(MeetingPromptRules.due([Self.event("a", startsIn: 2)], at: Self.now, asked: []) == nil)
        #expect(MeetingPromptRules.due([Self.event("a", startsIn: 1)], at: Self.now, asked: [])?.key == "a")
        #expect(MeetingPromptRules.due([Self.event("a", startsIn: -9)], at: Self.now, asked: [])?.key == "a")
        #expect(MeetingPromptRules.due([Self.event("a", startsIn: -10)], at: Self.now, asked: []) == nil)
        // A five-minute meeting that started six minutes ago is over: not suggested.
        #expect(MeetingPromptRules.due([Self.event("a", startsIn: -6, lasts: 5)], at: Self.now, asked: []) == nil)
    }

    @Test func aMeetingAlreadySuggestedIsNotSuggestedAgainAndTheEarliestComesFirst() {
        let events = [Self.event("late", startsIn: 0.5), Self.event("early", startsIn: -2)]
        #expect(MeetingPromptRules.due(events, at: Self.now, asked: [])?.key == "early")
        #expect(MeetingPromptRules.due(events, at: Self.now, asked: ["early"])?.key == "late")
        #expect(MeetingPromptRules.due(events, at: Self.now, asked: ["early", "late"]) == nil)
    }

    @Test func suggestionsAreRememberedForTwoDays() {
        let asked = ["old": Self.now.addingTimeInterval(-2 * 86_400 - 1), "new": Self.now.addingTimeInterval(-3600)]
        #expect(Set(MeetingPromptRules.pruned(asked, at: Self.now).keys) == ["new"])
    }

    @Test func upcomingMeetingsDecodeAsTheServerSendsThem() async throws {
        let server = StubServer { request in
            #expect(request.method == "GET")
            #expect(request.path == "/app/v1/meetings/upcoming")
            return .json(200, """
                {"events": [{"key": "abc@google.com|", "title": "Weekly sync", "start": "2026-12-04T10:00:00+01:00",
                 "end": "2026-12-04T10:30:00+01:00", "account": "work"}]}
                """)
        }
        let events = try await server.client.upcomingMeetings()
        #expect(events.map(\.title) == ["Weekly sync"])
        #expect(events.first?.start == Self.now)
        #expect(events.first?.account == "work")
    }

    @Test func callAppsAreKnownByBundleIDAndTheirHelpersOthersAreNot() {
        #expect(CallApp.of(bundleID: "us.zoom.xos")?.name == "Zoom")
        #expect(CallApp.of(bundleID: "com.google.Chrome.helper")?.browser == true)
        #expect(CallApp.of(bundleID: "com.microsoft.teams2")?.name == "Microsoft Teams")
        #expect(CallApp.of(bundleID: "com.apple.FaceTime")?.name == "FaceTime")
        // Seen on a real Mac: Teams' and Signal's helpers, and a browser's helper holding the microphone for a Meet call.
        #expect(CallApp.of(bundleID: "com.microsoft.teams2.modulehost")?.name == "Microsoft Teams")
        #expect(CallApp.of(bundleID: "org.whispersystems.signal-desktop.helper.Renderer")?.name == "Signal")
        #expect(CallApp.of(bundleID: "com.vivaldi.Vivaldi.helper")?.name == "Vivaldi")
        // Dictation apps and lookalike prefixes are not calls.
        #expect(CallApp.of(bundleID: "com.electron.wispr-flow") == nil)
        #expect(CallApp.of(bundleID: "us.zoom.xosfake") == nil)
        #expect(CallApp.of(bundleID: "") == nil)
    }

    @Test func aCallIsSuggestedOnceAfterTheAppHoldsTheMicrophoneLongEnough() {
        var watch = CallWatch()
        let zoom = CallApp.of(bundleID: "us.zoom.xos")!
        let t = Self.now
        #expect(watch.sample([zoom], at: t) == nil)
        #expect(watch.sample([zoom], at: t.addingTimeInterval(4)) == nil)
        #expect(watch.sample([zoom], at: t.addingTimeInterval(5)) == zoom)
        #expect(watch.sample([zoom], at: t.addingTimeInterval(60)) == nil)
        // A short drop (muting, switching devices) is the same call.
        #expect(watch.sample([], at: t.addingTimeInterval(70)) == nil)
        #expect(watch.sample([zoom], at: t.addingTimeInterval(80)) == nil)
        #expect(watch.sample([zoom], at: t.addingTimeInterval(90)) == nil)
        // Thirty seconds without the microphone ends it; the next call is suggested again.
        #expect(watch.sample([], at: t.addingTimeInterval(121)) == nil)
        #expect(!watch.inCall)
        #expect(watch.sample([zoom], at: t.addingTimeInterval(130)) == nil)
        #expect(watch.sample([zoom], at: t.addingTimeInterval(135)) == zoom)
    }

    @Test func aBrowserMustHoldTheMicrophoneThirtySeconds() {
        var watch = CallWatch()
        let chrome = CallApp.of(bundleID: "com.google.Chrome.helper")!
        #expect(watch.sample([chrome], at: Self.now) == nil)
        #expect(watch.sample([chrome], at: Self.now.addingTimeInterval(20)) == nil)
        // A browser that let go and took it again starts over: dictation in bursts is not a call.
        #expect(watch.sample([], at: Self.now.addingTimeInterval(21)) == nil)
        #expect(watch.sample([chrome], at: Self.now.addingTimeInterval(22)) == nil)
        #expect(watch.sample([chrome], at: Self.now.addingTimeInterval(51)) == nil)
        #expect(watch.sample([chrome], at: Self.now.addingTimeInterval(52)) == chrome)
    }

    @Test func aCallMarkedAsHandledIsNotSuggested() {
        var watch = CallWatch()
        let zoom = CallApp.of(bundleID: "us.zoom.xos")!
        watch.markInCall(at: Self.now)
        #expect(watch.sample([zoom], at: Self.now.addingTimeInterval(1)) == nil)
        #expect(watch.sample([zoom], at: Self.now.addingTimeInterval(10)) == nil)
    }
}
