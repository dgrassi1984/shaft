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

    /// Review 2026-12-04: answering the 10:00 suggestion at 09:59 marked a separate 10:07 meeting as asked.
    @Test func anAnswerCoversTheMeetingUnderWayNotALaterOne() {
        let events = [Self.event("now", startsIn: 1), Self.event("later", startsIn: 8), Self.event("over", startsIn: -12)]
        #expect(MeetingPromptRules.answeredWith(events, at: Self.now).map(\.key) == ["now"])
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
                 "end": "2026-12-04T10:30:00+01:00", "account": "work",
                 "join_url": "https://meet.google.com/abc-defg-hij"},
                 {"key": "b|", "title": "No link", "start": "2026-12-04T11:00:00+01:00",
                 "end": "2026-12-04T11:30:00+01:00", "account": "work", "join_url": null},
                 {"key": "c|", "title": "Older server", "start": "2026-12-04T12:00:00+01:00",
                 "end": "2026-12-04T12:30:00+01:00", "account": "work"}]}
                """)
        }
        let events = try await server.client.upcomingMeetings()
        #expect(events.map(\.title) == ["Weekly sync", "No link", "Older server"])
        #expect(events.first?.start == Self.now)
        #expect(events.first?.account == "work")
        #expect(events.map(\.joinURL?.absoluteString) == ["https://meet.google.com/abc-defg-hij", nil, nil])
    }

    /// Join & Record opens only an https link with a host: anything else on the event shows no button.
    @Test func onlyAnHttpsJoinLinkIsOffered() {
        func url(_ link: String?) -> URL? {
            UpcomingMeeting(key: "k", title: "t", start: Self.now, end: Self.now, account: "a", joinUrl: link).joinURL
        }
        #expect(url("https://us02web.zoom.us/j/123?pwd=x")?.host() == "us02web.zoom.us")
        #expect(url("HTTPS://teams.microsoft.com/l/meetup-join/x") != nil)
        #expect(url("http://meet.google.com/abc") == nil)
        #expect(url("zoommtg://zoom.us/join?confno=1") == nil)
        #expect(url("javascript:alert(1)") == nil)
        #expect(url("https:///nohost") == nil)
        #expect(url("") == nil)
        #expect(url(nil) == nil)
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
        // Sampled every 2 s in the app; every 20 s here, inside the 30 s gap.
        for second in stride(from: 20.0, through: 60, by: 20) {
            #expect(watch.sample([zoom], at: t.addingTimeInterval(second)) == nil)
        }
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

    /// Review 2026-12-04: after a pause in sampling (the switch off for minutes), the first sample of a new call
    /// refreshed the old call's last time before the gap was checked, and the new call was never suggested.
    @Test func aCallAfterAPauseInSamplingIsANewOne() {
        var watch = CallWatch()
        let zoom = CallApp.of(bundleID: "us.zoom.xos")!
        _ = watch.sample([zoom], at: Self.now)
        #expect(watch.sample([zoom], at: Self.now.addingTimeInterval(5)) == zoom)
        let later = Self.now.addingTimeInterval(600)
        #expect(watch.sample([zoom], at: later) == nil)
        #expect(!watch.inCall)
        #expect(watch.sample([zoom], at: later.addingTimeInterval(5)) == zoom)
    }

    @Test func aCallMarkedAsHandledIsNotSuggested() {
        var watch = CallWatch()
        let zoom = CallApp.of(bundleID: "us.zoom.xos")!
        watch.markInCall(at: Self.now)
        #expect(watch.sample([zoom], at: Self.now.addingTimeInterval(1)) == nil)
        #expect(watch.sample([zoom], at: Self.now.addingTimeInterval(10)) == nil)
    }
}
