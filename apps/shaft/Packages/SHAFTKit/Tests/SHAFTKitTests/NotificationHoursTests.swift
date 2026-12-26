import Testing
@testable import SHAFTKit

struct NotificationHoursTests {
    @Test func quietHoursCanWrapAndUseWholeHours() {
        let overnight = NotificationHours.Quiet("22-07")
        #expect(overnight == .hours(from: 22, to: 7))
        #expect(overnight?.value == "22-07")
        let day = NotificationHours.Quiet("9-17")
        #expect(day == .hours(from: 9, to: 17))
        #expect(day?.value == "09-17")
        #expect(NotificationHours.Quiet("") == .off)
        #expect(NotificationHours.Quiet.off.value.isEmpty)
        #expect(NotificationHours.Quiet(" +0 - ٢٣ ") == .hours(from: 0, to: 23))
    }

    @Test func turningQuietHoursBackOnUsesTheServerDefault() {
        #expect(NotificationHours.Quiet.enabledValue(serverDefault: "9-17") == "09-17")
        #expect(NotificationHours.Quiet.enabledValue(serverDefault: "") == nil)
        #expect(NotificationHours.Quiet.enabledValue(serverDefault: "night") == nil)
    }

    @Test(arguments: [" ", "9", "9-", "9--17", "22-22", "24-07", "22-24", "22:30-07:30", "night"])
    func badQuietHoursStayUnparsed(_ value: String) {
        #expect(NotificationHours.Quiet(value) == nil)
    }

    @Test func digestTimeKeepsMinutesAndWritesTwoDigits() {
        #expect(NotificationHours.digestMinutes("07:15") == 435)
        #expect(NotificationHours.digestMinutes("7:5") == 425)
        #expect(NotificationHours.digestMinutes(" +7 : ٥ ") == 425)
        #expect(NotificationHours.digestMinutes("23:59") == 1_439)
        #expect(NotificationHours.digestMinutes("00:00") == 0)
        #expect(NotificationHours.time(425) == "07:05")
        #expect(NotificationHours.time(1_439) == "23:59")
        #expect(NotificationHours.time(0) == "00:00")
    }

    @Test(arguments: ["", "7", "07:60", "24:00", "07:-1", "7:1.5", "07:15:00", "07:", "tomorrow"])
    func badDigestTimesStayUnparsed(_ value: String) {
        #expect(NotificationHours.digestMinutes(value) == nil)
    }

    @Test func wholeSettingsIncludeZeroAndKeepLargeValues() {
        #expect(NotificationHours.whole("0") == 0)
        #expect(NotificationHours.whole("1_000") == 1_000)
        #expect(NotificationHours.whole(String(Int.max)) == Int.max)
        #expect(NotificationHours.whole("-1") == nil)
        #expect(NotificationHours.whole("1__2") == nil)
        #expect(NotificationHours.whole("1.5") == nil)
        #expect(NotificationHours.whole("") == nil)
    }

    @Test func holdOffWarnsAboutEachSavedRestriction() throws {
        let both = try #require(NotificationHours(rows(hold: "0", quiet: "22-07", budget: "6"))?.warning)
        #expect(both == "Quiet hours (22:00 to 07:00) and the limit of 6 a day are saved but have no effect because holding is off on the server.")

        let quietOnly = try #require(NotificationHours(rows(hold: "0", quiet: "9-17", budget: "0"))?.warning)
        #expect(quietOnly == "Quiet hours (09:00 to 17:00) are saved but have no effect because holding is off on the server.")

        let limitOnly = try #require(NotificationHours(rows(hold: "0", quiet: "", budget: "6"))?.warning)
        #expect(limitOnly == "The limit of 6 a day is saved but has no effect because holding is off on the server.")
    }

    @Test func holdOffWarnsOnlyForValidActiveRestrictions() {
        #expect(NotificationHours(rows(hold: "0", quiet: "", budget: "0"))?.warning == nil)
        #expect(NotificationHours(rows(hold: "0", quiet: "bad", budget: "bad"))?.warning == nil)
        #expect(NotificationHours(rows(hold: "1", quiet: "22-07", budget: "6"))?.warning == nil)
        #expect(NotificationHours(rows(hold: "bad", quiet: "22-07", budget: "6"))?.warning == nil)
        #expect(NotificationHours(Array(rows(hold: "0", quiet: "22-07", budget: "6").dropLast())) == nil)
    }

    private func rows(hold: String, quiet: String, budget: String) -> [SupervisorSetting] {
        [("SHAFT_PUSH_HOLD", hold), ("SHAFT_QUIET_HOURS", quiet), ("SHAFT_DIGEST_AT", "07:15"),
         ("SHAFT_PUSH_BUDGET", budget), ("SHAFT_PUSH_TOPIC_HOURS", "4")].map { name, value in
            SupervisorSetting(name: name, value: value, source: "file", default: value, help: "", group: "",
                              services: [], web: true, inFile: value, notLive: [], env: nil, kind: "text", choices: [])
        }
    }
}
