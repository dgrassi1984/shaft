import SHAFTKit
import Testing

@MainActor
struct NotificationSettingsTests {
    @Test func changingLimitsCoalescesAndWarnsFromTheServerAnswer() async throws {
        let server = SetupStub()
        let current = Self.listing(budget: "6")
        let saved = Self.listing(budget: "8", said: "Saved. Restart web.", notLive: #"["web"]"#)
        server.answer { request in .init(200, request.method == "GET" ? current : saved) }
        let client = APIClient(credential: server.credential, session: server.session)
        let settings = NotificationSettings()
        await settings.load(client)
        let hours = try #require(settings.hours)

        settings.change(hours.budget, to: "7", using: client, delay: .seconds(30))
        #expect(settings.value(of: hours.budget) == "7")
        #expect(settings.hours?.warning?.contains("limit of 6 a day") == true)
        #expect(settings.change(hours.hold, to: "1", using: client) == nil)
        let change = try #require(settings.change(hours.budget, to: "8", using: client))
        await change.value

        #expect(settings.hours?.warning?.contains("limit of 8 a day") == true)
        #expect(settings.said == "Saved. Restart web.")
        #expect(settings.hours?.budget.notLive == ["web"])
        let post = try #require(server.requests.last)
        #expect(server.requests.map(\.method) == ["GET", "POST"])
        #expect(post.json as? [String: String] == ["key": "SHAFT_PUSH_BUDGET", "value": "8", "saw": "6"])
    }

    @Test func refusalRestoresTheValueAndConflictReloadsIt() async throws {
        let server = SetupStub()
        let current = Self.listing(budget: "6")
        server.answer { _ in .init(200, current) }
        let client = APIClient(credential: server.credential, session: server.session)
        let settings = NotificationSettings()
        await settings.load(client)
        let hours = try #require(settings.hours)

        server.answer { _ in .init(503, #"{"error":{"code":"unavailable","message":"Try again later."}}"#) }
        await settings.change(hours.budget, to: "7", using: client)?.value
        #expect(settings.value(of: hours.budget) == "6")
        #expect(settings.changeError == "Try again later.")

        let fresh = Self.listing(budget: "9")
        server.answer { request in
            if request.method == "GET" { return .init(200, fresh) }
            return .init(409, #"{"error":{"code":"refused","message":"Changed elsewhere."}}"#)
        }
        await settings.change(hours.budget, to: "7", using: client)?.value
        #expect(settings.hours?.warning?.contains("limit of 9 a day") == true)
        #expect(settings.hours?.budget.value == "9")
        #expect(settings.changeError == "Changed elsewhere.")
        #expect(server.requests.map(\.method) == ["GET", "POST", "POST", "GET"])
    }

    @Test func quietHoursCanBeDisabledAndRestoredWhileHoldingIsOff() async throws {
        let server = SetupStub()
        let current = Self.listing(budget: "0", quiet: "22-07")
        let disabled = Self.listing(budget: "0", quiet: "")
        server.answer { request in .init(200, request.method == "GET" ? current : disabled) }
        let client = APIClient(credential: server.credential, session: server.session)
        let settings = NotificationSettings()
        await settings.load(client)
        let enabled = try #require(settings.hours)

        await settings.change(enabled.quiet, to: "", using: client)?.value
        let off = try #require(settings.hours)
        #expect(off.warning == nil)

        server.answer { _ in .init(200, current) }
        let defaultHours = try #require(NotificationHours.Quiet.enabledValue(serverDefault: off.quiet.default))
        await settings.change(off.quiet, to: defaultHours, using: client)?.value
        #expect(settings.hours?.warning?.contains("22:00 to 07:00") == true)
        let writes = server.requests.filter { $0.method == "POST" }.compactMap { $0.json as? [String: String] }
        #expect(writes == [
            ["key": "SHAFT_QUIET_HOURS", "value": "", "saw": "22-07"],
            ["key": "SHAFT_QUIET_HOURS", "value": "22-07", "saw": ""]
        ])
    }

    @Test func oldServersAndReadOnlySettings() async throws {
        let server = SetupStub()
        let client = APIClient(credential: server.credential, session: server.session)
        let settings = NotificationSettings()
        await settings.load(client)
        #expect(settings.hours == nil)
        #expect(settings.loadError == nil)

        let locked = Self.listing(budget: "6", quietWeb: false, topicEnv: #""4""#)
        server.answer { _ in .init(200, locked) }
        await settings.load(client)
        let hours = try #require(settings.hours)
        #expect(settings.change(hours.quiet, to: "", using: client) == nil)
        #expect(settings.change(hours.topic, to: "0", using: client) == nil)
        #expect(settings.canEdit(hours.budget))
        #expect(server.requests.map(\.method) == ["GET", "GET"])
    }

    private static func listing(budget: String, said: String = "", notLive: String = "[]",
                                quiet: String = "22-07", quietWeb: Bool = true, topicEnv: String = "null") -> String {
        func row(_ key: String, _ value: String, web: Bool = true, env: String = "null",
                 notLive: String = "[]", defaultValue: String? = nil) -> String {
            #"{"name":"SHAFT_\#(key)","value":"\#(value)","source":"file","default":"\#(defaultValue ?? value)","help":"","group":"","services":["web"],"web":\#(web),"in_file":"\#(value)","not_live":\#(notLive),"env":\#(env),"kind":"text","choices":[]}"#
        }
        let rows = [row("PUSH_HOLD", "0"), row("QUIET_HOURS", quiet, web: quietWeb, defaultValue: "22-07"), row("DIGEST_AT", "07:15"),
                    row("PUSH_BUDGET", budget, notLive: notLive), row("PUSH_TOPIC_HOURS", "4", env: topicEnv)]
        return #"{"file":"settings.env","said":"\#(said)","settings":[\#(rows.joined(separator: ","))]}"#
    }
}
