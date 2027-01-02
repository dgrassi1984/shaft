import Foundation
import Testing
@testable import SHAFTKit

/// The setup routes (docs/app-api.md §18) as the Mac app's wizard calls them: the method, the path, the body the server
/// checks field by field, and the answers decoded from the server's own fixtures.
struct SetupAPITests {
    static func fixture(_ name: String) -> String {
        String(decoding: try! DecodingTests.fixture(name), as: UTF8.self)
    }

    @Test func drivesAreTheFourPresetsInOrder() async throws {
        let server = StubServer { _ in .json(200, Self.fixture("setup-drives")) }
        let drives = try await server.client.setupDrives()
        #expect(drives.drives.map(\.id) == ["assistant", "research", "builder", "improve"])
        let request = try #require(server.requests.first)
        #expect((request.method, request.path) == ("GET", "/app/v1/setup/drives"))
    }

    @Test func aSecretGoesInTheBodyAloneAndNeverComesBack() async throws {
        let server = StubServer { _ in .json(200, #"{"said": "OPENROUTER_API_KEY saved"}"#) }
        let said = try await server.client.setupSecret(name: "OPENROUTER_API_KEY", value: "sk-or-secret")
        #expect(said.said == "OPENROUTER_API_KEY saved")
        let request = try #require(server.requests.first)
        #expect((request.method, request.path) == ("POST", "/app/v1/setup/secret"))
        #expect(request.json as? [String: String] == ["name": "OPENROUTER_API_KEY", "value": "sk-or-secret"])
        #expect(!request.url.absoluteString.contains("sk-or-secret"))
    }

    @Test func setupSecretsReadsTheNamesOfSavedKeys() async throws {
        let server = StubServer { _ in .json(200, #"{"names":["SCRAPEBADGER_API_KEY","HF_TOKEN"]}"#) }
        let answer = try await server.client.setupSecrets()
        #expect(answer.names == ["SCRAPEBADGER_API_KEY", "HF_TOKEN"])
        let request = try #require(server.requests.first)
        #expect((request.method, request.path) == ("GET", "/app/v1/setup/secrets"))
        #expect(request.json == nil)
    }

    @Test func aProviderRequestSendsOnlyItsFieldsInTheServersNames() async throws {
        let server = StubServer { _ in .json(200, Self.fixture("setup-provider")) }
        let answer = try await server.client.setupProvider(ProviderRequest(provider: "openrouter"))
        #expect(answer.model == "openrouter/a")
        #expect(answer.off == [.init(function: "coding", why: "no openrouter coder is configured")])
        #expect(try #require(server.requests.first).json as? [String: String] == ["provider": "openrouter"])

        _ = try await server.client.setupProvider(ProviderRequest(
            provider: "custom", model: "big", judgeModel: "small", baseUrl: "https://host/v1", priceIn: 1.5,
            priceOut: 4, judgePriceIn: 0, judgePriceOut: 0.25, vision: true))
        let body = try #require(server.requests.last?.json)
        #expect(Set(body.keys) == ["provider", "model", "judge_model", "base_url", "price_in", "price_out",
                                   "judge_price_in", "judge_price_out", "vision"])
        #expect(body["base_url"] as? String == "https://host/v1")
        #expect(body["price_in"] as? Double == 1.5)
        #expect(body["judge_price_in"] as? Double == 0)
        #expect(body["vision"] as? Bool == true)
        #expect(try #require(server.requests.last).timeout >= 120)
    }

    @Test func aCheckKeepsEveryModelsRow() async throws {
        let server = StubServer { _ in .json(200, Self.fixture("setup-check")) }
        let check = try await server.client.checkProvider("openrouter")
        #expect(!check.ok)
        #expect(check.models.map(\.error) == [nil, "OpenRouter HTTP 401: no key"])
        let request = try #require(server.requests.first)
        #expect((request.method, request.path) == ("POST", "/app/v1/setup/provider/check"))
        #expect(request.json as? [String: String] == ["provider": "openrouter"])
        #expect(request.timeout >= 180)
    }

    @Test func creatingSendsTheFiveFieldsAndARefusalKeepsWhatWasDone() async throws {
        let errors = try #require(try JSONSerialization.jsonObject(with: DecodingTests.fixture("setup-errors")) as? [String: Any])
        let refused = try JSONSerialization.data(withJSONObject: try #require((errors["refused"] as? [String: Any])?["body"]))
        let server = StubServer { request in
            request.json?["name"] as? String == "other"
                ? .json(409, String(decoding: refused, as: UTF8.self))
                : .json(200, Self.fixture("setup-instance"))
        }
        let made = try await server.client.setupInstance(name: "ledger", operator: "Ada", model: "openrouter/x",
                                                         drive: "Keep the ledgers.", autonomy: "own")
        #expect(made == SetupInstanceResponse(instance: "ledger", done: ["new", "config", "drive"], paused: true))
        let request = try #require(server.requests.first)
        #expect(request.path == "/app/v1/setup/instance")
        #expect(request.json as? [String: String] == ["name": "ledger", "operator": "Ada", "model": "openrouter/x",
                                                      "drive": "Keep the ledgers.", "autonomy": "own"])
        #expect(request.timeout >= 200)
        let error = await #expect(throws: APIError.self) {
            _ = try await server.client.setupInstance(name: "other", operator: "Ada", model: "m", drive: "d", autonomy: "own")
        }
        guard case .server(409, let body) = error else { Issue.record("not a refusal: \(String(describing: error))"); return }
        #expect(body.done == ["new"])
        #expect(error?.message == "LLM_MODEL: no such model.")
    }

    @Test func newInstanceModelsDecodeAsTheModelSetting() async throws {
        let server = StubServer { _ in .json(200, Self.fixture("setup-models")) }
        let models = try await server.client.setupModels()
        #expect(!models.value.isEmpty)
        #expect(models.choices.contains { $0.model == models.value })
        #expect(models.backend == models.choices.first { $0.model == models.value }?.backend)
        #expect(Set((models.backends ?? []).map(\.id)) == Set(models.choices.compactMap(\.backend)))
        let request = try #require(server.requests.first)
        #expect((request.method, request.path) == ("GET", "/app/v1/setup/models"))
    }

    @Test func deletingSendsTheTypedNameAndWaitsForTheArchive() async throws {
        let server = StubServer { _ in .json(200, Self.fixture("instance-delete")) }
        let answer = try await server.client.deleteInstance("wisp")
        #expect(answer == DeleteInstanceResponse(deleted: "wisp", archive: ".supervisor/deleted/wisp-20261204-120000.tar.gz"))
        let request = try #require(server.requests.first)
        #expect((request.method, request.path) == ("POST", "/app/v1/instances/wisp/delete"))
        #expect(request.json as? [String: String] == ["confirm": "wisp"])
        #expect(request.timeout >= 450)                 // kill (≤150 s) then delete (≤300 s) on the server
    }

    @Test func deletingWithUnsavedDocumentsSendsTheConfirmationToken() async throws {
        let server = StubServer { _ in .json(200, Self.fixture("instance-delete")) }
        _ = try await server.client.deleteInstance("wisp", unsaved: "0123456789abcdef")
        let request = try #require(server.requests.first)
        #expect((request.method, request.path) == ("POST", "/app/v1/instances/wisp/delete"))
        #expect(request.json as? [String: String] == ["confirm": "wisp", "unsaved": "0123456789abcdef"])
    }

    @Test func accessIsReadAndGrantedWithOnlyItsFields() async throws {
        let server = StubServer { _ in .json(200, Self.fixture("access")) }
        let read = try await server.client.access("wisp")
        _ = try await server.client.grantAccess("wisp", .folder("/Users/ada/Notes"))
        _ = try await server.client.grantAccess("wisp", .folderRevoke("/Users/ada/Notes"))
        _ = try await server.client.grantAccess("wisp", .browser)
        #expect(read.instance == "wisp")
        #expect(read.chat.first?.signed == false)
        let requests = server.requests
        #expect(requests.map { "\($0.method) \($0.path)" } == ["GET /app/v1/access/wisp", "POST /app/v1/access/wisp",
                                                              "POST /app/v1/access/wisp", "POST /app/v1/access/wisp"])
        #expect(requests[1].json as? [String: String] == ["grant": "folder", "action": "grant", "what": "/Users/ada/Notes"])
        #expect(requests[2].json as? [String: String] == ["grant": "folder", "action": "revoke", "what": "/Users/ada/Notes"])
        #expect(requests[3].json as? [String: String] == ["grant": "browser", "action": "grant"])
        // The browser's grant may install Chromium first (900 s on the server): the request waits longer than that.
        #expect(requests[3].timeout > 900)
        #expect(requests[1].timeout < 900)
    }

    @Test(arguments: [false, true])
    func folderGrantSendsTheSpecifiedMode(writable: Bool) async throws {
        let server = StubServer { _ in .json(200, Self.fixture("access")) }
        _ = try await server.client.grantAccess("example", .folder("/srv/Notes", writable: writable))
        var body = try #require(server.requests.first?.json)
        let sentMode = body.removeValue(forKey: "writable") as? Bool
        #expect(sentMode == writable)
        #expect(body as? [String: String] == ["grant": "folder", "action": "grant", "what": "/srv/Notes"])
    }

    @Test func accessDecodesSharedFoldersInGrantOrderAndAcceptsOlderServers() throws {
        let reason = "This folder is read-only because it contains the symbolic link old-notes."
        let reasonField = #", "read_only_because": "\#(reason)""#
        let current = """
            {"instance": "example", "folder": "/srv/Notes", "folders_writable": true,
             "folders": [{"label": "notes", "path": "/srv/Notes", "write": true\(reasonField)},
                         {"label": "archive", "path": "/srv/Archive", "write": false}],
             "granted": {"label": "notes", "path": "/srv/Notes", "write": true\(reasonField)},
             "browser": {"run": false}, "web_search": false, "telegram": false,
             "mail": [], "calendar": [], "drive": [], "chat": [], "google_accounts": []}
            """
        let legacy = """
            {"instance": "example", "folder": "/srv/Notes",
             "browser": {"run": false}, "web_search": false, "telegram": false,
             "mail": [], "calendar": [], "drive": [], "chat": [], "google_accounts": []}
            """
        let decoder = SHAFTJSON.decoder()
        let access = try decoder.decode(AccessResponse.self, from: Data(current.utf8))
        #expect(access.foldersWritable == true)
        #expect(access.folders == [
            .init(label: "notes", path: "/srv/Notes", write: true, readOnlyBecause: reason),
            .init(label: "archive", path: "/srv/Archive", write: false)
        ])
        #expect(access.granted == access.folders?.first)
        #expect(access.folder == "/srv/Notes")

        let beforeModes = current.replacingOccurrences(of: #", "folders_writable": true"#, with: "")
            .replacingOccurrences(of: reasonField, with: "")
            .replacingOccurrences(of: #", "write": true"#, with: "")
            .replacingOccurrences(of: #", "write": false"#, with: "")
        let readOnly = try decoder.decode(AccessResponse.self, from: Data(beforeModes.utf8))
        #expect(readOnly.foldersWritable == nil)
        #expect(readOnly.folders == [
            .init(label: "notes", path: "/srv/Notes"),
            .init(label: "archive", path: "/srv/Archive")
        ])
        #expect(readOnly.granted == readOnly.folders?.first)

        let oldAccess = try decoder.decode(AccessResponse.self, from: Data(legacy.utf8))
        #expect(oldAccess.folders == nil)
        #expect(oldAccess.messengers == nil)
        #expect(oldAccess.folder == "/srv/Notes")
    }

    @Test func remarkableDecodesOptionalAccessAndBothStatusShapes() async throws {
        let status = #""installed":true,"paired":true,"problem":null,"connect_url":"https://example.test/connect","client":"fixture""#
        let access = """
            {"instance":"example","browser":{"run":false},"web_search":false,"telegram":false,
             "mail":[],"calendar":[],"drive":[],"chat":[],"google_accounts":[]}
            """
        let current = access.dropLast() + #","remarkable":{"on":true,"paired":true,"connect_url":"https://example.test/connect"}}"#
        let decoder = SHAFTJSON.decoder()
        let tablet = try #require(decoder.decode(AccessResponse.self, from: Data(current.utf8)).remarkable)
        #expect(tablet.on && tablet.paired)
        #expect(tablet.connectUrl == "https://example.test/connect")
        #expect(try decoder.decode(AccessResponse.self, from: Data(access.utf8)).remarkable == nil)

        let server = StubServer { request in
            switch request.path {
            case "/app/v1/remarkable": .json(200, "{" + status + #","instances":{"example":true}}"#)
            case "/app/v1/remarkable/pair": .json(200, "{" + status + #","said":"paired"}"#)
            default: .json(200, "{" + status.replacingOccurrences(of: #""paired":true"#, with: #""paired":false"#) + "}")
            }
        }
        let read = try await server.client.remarkableStatus()
        let paired = try await server.client.pairRemarkable(code: " ABCDEFGH ")
        let unpaired = try await server.client.unpairRemarkable()
        #expect(read.instances == ["example": true])
        #expect(read.connectUrl == tablet.connectUrl)
        #expect(paired.paired && paired.said == "paired" && paired.instances == nil)
        #expect(!unpaired.paired)
        #expect(server.requests.map { "\($0.method) \($0.path)" } == [
            "GET /app/v1/remarkable", "POST /app/v1/remarkable/pair", "POST /app/v1/remarkable/unpair",
        ])
        let pair = try #require(server.requests.dropFirst().first)
        #expect(pair.json as? [String: String] == ["code": "abcdefgh"])
        #expect(pair.timeout > 300)
    }

    @Test func messengerRoutesDecodeAndSendOnlyTheirFields() async throws {
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/messengers/signal/chats":
                return .json(409, #"{"error":{"code":"refused","message":"Allow Signal first."}}"#)
            case "/app/v1/messengers/whatsapp/chats":
                return .json(200, #"""
                    {"app":"whatsapp","chats":[{"id":"hike","name":"Hike","kind":"group","last":"2026-12-01 10:11"},
                                              {"id":"ren","name":"Ren","kind":"dm","last":null}]}
                    """#)
            case "/app/v1/messengers/signal/allow":
                return .json(200, #"{"said":"Choose Always Allow."}"#)
            default:
                return .json(200, #"""
                    {"instance":"ledger","browser":{"run":false},"web_search":false,"telegram":false,
                     "mail":[],"calendar":[],"drive":[],"chat":[],"google_accounts":[],
                     "messengers":[{"app":"signal","name":"Signal","state":"needs-keychain","problem":"Allow Signal first.",
                                   "all":false,"chats":[]},
                                  {"app":"whatsapp","name":"WhatsApp","state":"ready","problem":null,
                                   "all":true,"chats":[{"id":"ren","name":"Ren"}]}]}
                    """#)
            }
        }
        let chats = try await server.client.messengerChats("whatsapp")
        #expect(chats.app == "whatsapp")
        #expect(chats.chats.map(\.id) == ["hike", "ren"])
        #expect(chats.chats.map(\.kind) == ["group", "dm"])
        #expect(chats.chats.map(\.last) == ["2026-12-01 10:11", nil])
        let error = await #expect(throws: APIError.self) { _ = try await server.client.messengerChats("signal") }
        #expect(error?.message == "Allow Signal first.")
        let prompt = try await server.client.allowSignal()
        #expect(prompt.said == "Choose Always Allow.")
        let access = try await server.client.grantAccess("ledger", .messenger(app: "whatsapp", id: "ren"))
        #expect(access.messengers?.first?.state == "needs-keychain")
        #expect(access.messengers?.first?.problem == "Allow Signal first.")
        #expect(access.messengers?.last?.all == true)
        #expect(access.messengers?.last?.chats.map(\.name) == ["Ren"])
        _ = try await server.client.grantAccess("ledger", .messenger(app: "whatsapp", action: "revoke"))

        let requests = server.requests
        #expect(requests.map { "\($0.method) \($0.path)" } == [
            "GET /app/v1/messengers/whatsapp/chats", "GET /app/v1/messengers/signal/chats",
            "POST /app/v1/messengers/signal/allow", "POST /app/v1/access/ledger", "POST /app/v1/access/ledger"
        ])
        #expect(requests[2].json?.isEmpty == true)
        #expect(requests[3].json as? [String: String] ==
                ["grant": "messenger", "action": "grant", "app": "whatsapp", "what": "ren"])
        #expect(NSDictionary(dictionary: requests[4].json ?? [:]) ==
                NSDictionary(dictionary: ["grant": "messenger", "action": "revoke", "app": "whatsapp", "all": true]))
    }

    @Test func askFirstDecodesWhenPresentAndIsOptionalForOlderServers() throws {
        let legacy = #"""
            {"instance":"example","browser":{"run":false},"web_search":false,"telegram":false,
             "mail":[],"calendar":[],"drive":[],"chat":[],"google_accounts":[]}
            """#
        let current = legacy.dropLast() + #","ask_first":{"on":true,"overreach":true}}"#
        let decoder = SHAFTJSON.decoder()
        #expect(try decoder.decode(AccessResponse.self, from: Data(legacy.utf8)).askFirst == nil)
        let setting = try #require(decoder.decode(AccessResponse.self, from: Data(current.utf8)).askFirst)
        #expect(setting.on && setting.overreach)
    }

    @Test(arguments: ["grant", "revoke"])
    func askFirstSendsOnlyGrantAndAction(_ action: String) async throws {
        let server = StubServer { _ in
            .json(200, #"""
                {"instance":"example","browser":{"run":false},"web_search":false,"telegram":false,
                 "mail":[],"calendar":[],"drive":[],"chat":[],"google_accounts":[],
                 "ask_first":{"on":\#(action == "grant"),"overreach":false}}
                """#)
        }
        let access = try await server.client.grantAccess("example", AccessGrant(grant: "ask_first", action: action))
        #expect(access.askFirst?.on == (action == "grant"))
        let request = try #require(server.requests.first)
        #expect((request.method, request.path) == ("POST", "/app/v1/access/example"))
        #expect(request.json as? [String: String] == ["grant": "ask_first", "action": action])
    }

    @Test func allowancesAreOptionalAndDecodeWithKnownAndUnknownApps() throws {
        let legacy = #"""
            {"instance":"example","browser":{"run":false},"web_search":false,"telegram":false,
             "mail":[],"calendar":[],"drive":[],"chat":[],"google_accounts":[]}
            """#
        let current = legacy.dropLast() + #"""
            ,"allowances":{"active":[
                {"id":"a-example","app":"ssh","label":"Example box","detail":"uptime",
                 "created":"2026-12-25T10:00:00+01:00","expires":"2027-01-01T10:00:00+01:00","uses":20,"used":3},
                {"id":"a-future","app":"future","label":"Example request","detail":"Example",
                 "created":"2026-12-25T10:00:00+01:00","expires":"2027-01-01T10:00:00+01:00","uses":20,"used":0}
             ],"log":[{"ts":"2026-12-25T10:30:00+01:00","id":"a-example","label":"Example box",
                       "allowed":false,"why":"you stopped it"}]}}
            """#
        let decoder = SHAFTJSON.decoder()
        #expect(try decoder.decode(AccessResponse.self, from: Data(legacy.utf8)).allowances == nil)
        let allowances = try #require(decoder.decode(AccessResponse.self, from: Data(current.utf8)).allowances)
        #expect(allowances.active.map(\.app) == ["ssh", "future"])
        let active = try #require(allowances.active.first)
        #expect(active.id == "a-example")
        #expect(active.label == "Example box")
        #expect(active.detail == "uptime")
        #expect(active.created == SHAFTJSON.parseStamp("2026-12-25T09:00:00Z"))
        #expect(active.expires == SHAFTJSON.parseStamp("2027-01-01T09:00:00Z"))
        #expect(active.uses == 20 && active.used == 3)
        let attempt = try #require(allowances.log.first)
        #expect(attempt.ts == SHAFTJSON.parseStamp("2026-12-25T09:30:00Z"))
        #expect(attempt.id == active.id && attempt.label == active.label)
        #expect(!attempt.allowed && attempt.why == "you stopped it")
    }

    @Test func stoppingAnAllowanceSendsOnlyGrantActionAndID() async throws {
        let server = StubServer { _ in
            .json(200, #"""
                {"instance":"example","browser":{"run":false},"web_search":false,"telegram":false,
                 "mail":[],"calendar":[],"drive":[],"chat":[],"google_accounts":[],
                 "allowances":{"active":[],"log":[]}}
                """#)
        }
        let access = try await server.client.grantAccess("example", AccessGrant(grant: "allowance", action: "revoke",
                                                                               what: "a-example"))
        #expect(access.allowances?.active.isEmpty == true)
        let request = try #require(server.requests.first)
        #expect((request.method, request.path) == ("POST", "/app/v1/access/example"))
        #expect(request.json as? [String: String] == ["grant": "allowance", "action": "revoke", "what": "a-example"])
    }

    @Test func appleRemindersDecodeRequestsAndTolerateUnknownStatesAndOlderServers() async throws {
        let legacy = """
            {"instance":"example","browser":{"run":false},"web_search":false,"telegram":false,
             "mail":[],"calendar":[],"drive":[],"chat":[],"google_accounts":[]}
            """
        let decoder = SHAFTJSON.decoder()
        #expect(try decoder.decode(AccessResponse.self, from: Data(legacy.utf8)).appleReminders == nil)

        let unknownState = legacy.dropLast() + #"""
            ,"apple_reminders":{"state":"future-state","problem":"Needs an update.","all":false,"lists":[]}}
            """#
        let unknown = try #require(decoder.decode(AccessResponse.self, from: Data(unknownState.utf8)).appleReminders)
        #expect(unknown.state == "future-state")
        #expect(unknown.problem == "Needs an update.")
        #expect(!unknown.all && unknown.lists.isEmpty)

        let readyJSON = #"""
            {"instance":"ledger","browser":{"run":false},"web_search":false,"telegram":false,
             "mail":[],"calendar":[],"drive":[],"chat":[],"google_accounts":[],
             "apple_reminders":{"state":"ready","problem":null,"all":false,
               "lists":[{"id":"l1","name":"Shopping","account":"iCloud","writable":true,"granted":true,"present":true},
                        {"id":"l2","name":"Shared","account":"Work","writable":false,"granted":false,"present":true},
                        {"id":"l3","name":"Old","account":"iCloud","writable":true,"granted":true,"present":false}]}}
            """#
        let server = StubServer { request in
            if request.path == "/app/v1/apple-reminders/allow" {
                return .json(200, #"{"said":"Allow Reminders on the server Mac."}"#)
            }
            return .json(200, readyJSON)
        }
        let prompt = try await server.client.allowAppleReminders()
        #expect(prompt.said == "Allow Reminders on the server Mac.")
        let access = try await server.client.grantAccess("ledger", .appleRemindersAll())
        let reminders = try #require(access.appleReminders)
        #expect(reminders.state == "ready" && reminders.problem == nil && !reminders.all)
        #expect(reminders.lists == [
            .init(id: "l1", name: "Shopping", account: "iCloud", writable: true, granted: true, present: true),
            .init(id: "l2", name: "Shared", account: "Work", writable: false, granted: false, present: true),
            .init(id: "l3", name: "Old", account: "iCloud", writable: true, granted: true, present: false),
        ])
        _ = try await server.client.grantAccess("ledger", .appleRemindersAll(action: "revoke"))
        _ = try await server.client.grantAccess("ledger", .appleReminders(id: "l1"))
        _ = try await server.client.grantAccess("ledger", .appleReminders(id: "l1", action: "revoke"))

        let requests = server.requests
        #expect(requests.map { "\($0.method) \($0.path)" } == [
            "POST /app/v1/apple-reminders/allow",
            "POST /app/v1/access/ledger",
            "POST /app/v1/access/ledger",
            "POST /app/v1/access/ledger",
            "POST /app/v1/access/ledger",
        ])
        #expect(requests[0].json?.isEmpty == true)
        #expect(NSDictionary(dictionary: requests[1].json ?? [:]) ==
                NSDictionary(dictionary: ["grant": "apple_reminders", "action": "grant", "all": true]))
        #expect(NSDictionary(dictionary: requests[2].json ?? [:]) ==
                NSDictionary(dictionary: ["grant": "apple_reminders", "action": "revoke", "all": true]))
        #expect(requests[3].json as? [String: String] ==
                ["grant": "apple_reminders", "action": "grant", "what": "l1"])
        #expect(requests[4].json as? [String: String] ==
                ["grant": "apple_reminders", "action": "revoke", "what": "l1"])
    }

    @Test func googlePickersReadLiveAndGrantsSendOnlyTheirFields() async throws {
        let server = StubServer { request in
            request.path.hasSuffix("/labels") ? .json(200, Self.fixture("google-labels"))
                : request.path.hasSuffix("/calendars") ? .json(200, Self.fixture("google-calendars"))
                : .json(200, Self.fixture("access"))
        }
        let labels = try await server.client.googleLabels("work")
        #expect(labels.labels == ["Assistant", "Receipts"])
        let calendars = try await server.client.googleCalendars("work")
        #expect(calendars.calendars.map(\.id) == ["me@example.com", "team@group.calendar.google.com"])
        #expect(calendars.calendars.first?.primary == true)
        for grant in [AccessGrant.mail(alias: "work", label: "Receipts"),
                      .mail(alias: "work", label: "Receipts", writable: true),
                      .mailAll(alias: "work", writable: true),
                      .mailAll(alias: "work", action: "revoke"),
                      .calendar(alias: "work", id: "team@group.calendar.google.com", writable: false),
                      .calendar(alias: "work", id: "me@example.com", writable: true),
                      .drive(alias: "work", all: false), .drive(alias: "work", all: true), .chat(alias: "work"),
                      .mail(alias: "work", label: "Receipts", action: "revoke"),
                      .calendarWriteRevoked(alias: "work", id: "me@example.com"),
                      .calendar(alias: "work", id: "me@example.com", writable: false, action: "revoke"),
                      .chat(alias: "work", action: "revoke"),
                      .chatSigned(alias: "work"), .chatSigned(alias: "work", action: "revoke")] {
            _ = try await server.client.grantAccess("ledger", grant)
        }
        let requests = server.requests
        #expect(requests.prefix(2).map { "\($0.method) \($0.path)" } == ["GET /app/v1/google/work/labels",
                                                                        "GET /app/v1/google/work/calendars"])
        let bodies = requests.dropFirst(2).map { NSDictionary(dictionary: $0.json ?? [:]) }
        let expected: [[String: Any]] = [
            ["grant": "mail", "action": "grant", "alias": "work", "what": "Receipts"],
            ["grant": "mail", "action": "grant", "alias": "work", "what": "Receipts", "writable": true],
            ["grant": "mail", "action": "grant", "alias": "work", "all": true, "writable": true],
            ["grant": "mail", "action": "revoke", "alias": "work", "all": true],
            ["grant": "calendar", "action": "grant", "alias": "work", "what": "team@group.calendar.google.com"],
            ["grant": "calendar", "action": "grant", "alias": "work", "what": "me@example.com", "writable": true],
            ["grant": "drive", "action": "grant", "alias": "work"],
            ["grant": "drive", "action": "grant", "alias": "work", "all": true],
            ["grant": "chat", "action": "grant", "alias": "work"],
            // A label taken back; a calendar no longer written (revoke-write: still read); one taken back; Chat off.
            ["grant": "mail", "action": "revoke", "alias": "work", "what": "Receipts"],
            ["grant": "calendar", "action": "revoke", "alias": "work", "what": "me@example.com", "writable": true],
            ["grant": "calendar", "action": "revoke", "alias": "work", "what": "me@example.com"],
            ["grant": "chat", "action": "revoke", "alias": "work"],
            ["grant": "chat", "action": "grant", "alias": "work", "signed": true],
            ["grant": "chat", "action": "revoke", "alias": "work", "signed": true],
        ]
        #expect(bodies == expected.map { NSDictionary(dictionary: $0) })
        #expect(requests.dropFirst(2).allSatisfy { $0.path == "/app/v1/access/ledger" && $0.method == "POST" })
    }

    @Test func aTelegramTokenGoesInTheBodyAlone() async throws {
        let server = StubServer { _ in .json(200, #"{"said": "saved: ledger answers on Telegram"}"#) }
        let said = try await server.client.setupTelegram(name: "ledger", token: "123:secret")
        #expect(said.said == "saved: ledger answers on Telegram")
        let request = try #require(server.requests.first)
        #expect((request.method, request.path) == ("POST", "/app/v1/setup/telegram"))
        #expect(request.json as? [String: String] == ["name": "ledger", "token": "123:secret"])
        #expect(!request.url.absoluteString.contains("secret"))
    }

    @Test func telegramPairStatusAndServiceDecodeTheServersAnswers() async throws {
        let server = StubServer { request in
            request.path.hasSuffix("/service") ? .json(200, #"{"said": "telegram installed"}"#)
                : .json(200, Self.fixture("setup-telegram-pair"))
        }
        let pair = try await server.client.telegramPair("wisp")
        #expect(pair.code == "C0FFEE12")
        #expect(pair.minutes == 10)
        #expect(pair.bot == "wisp_bot")
        #expect(!pair.ready)                                   // not paired yet
        let status = try await server.client.telegramStatus("wisp")
        #expect(status.service)
        _ = try await server.client.telegramService()
        let requests = server.requests
        #expect(requests.map { "\($0.method) \($0.path)" } == ["POST /app/v1/setup/telegram/pair/wisp",
                                                              "GET /app/v1/setup/telegram/status/wisp",
                                                              "POST /app/v1/setup/telegram/service"])
        #expect(requests[0].json?.isEmpty == true)
        #expect(requests[2].timeout >= 90)
    }

    @Test func autonomyAndHelloNameTheInstance() async throws {
        let server = StubServer { request in
            request.path.hasPrefix("/app/v1/setup/autonomy/")
                ? .json(200, Self.fixture("setup-autonomy")) : .json(200, Self.fixture("setup-hello"))
        }
        let chosen = try await server.client.setupAutonomy("wisp", then: "stay")
        #expect(chosen == SetupAutonomyResponse(instance: "wisp", then: "stay"))
        let hello = try await server.client.setupHello("wisp")
        #expect(hello.chat.id == "web-00000000000000a1")
        let requests = server.requests
        #expect(requests.map(\.path) == ["/app/v1/setup/autonomy/wisp", "/app/v1/setup/hello/wisp"])
        #expect(requests[0].json as? [String: String] == ["then": "stay"])
        #expect(requests.allSatisfy { $0.method == "POST" })
    }

    @Test func fillInstanceLoginSendsCredentialsOnlyInTheBody() async throws {
        let server = StubServer { _ in
            .json(200, #"{"keys":[],"warning":"Service unreachable."}"#)
        }

        let reply = try await server.client.fillInstanceLogin("example", name: "petshop", username: "operator",
                                                              password: "  sample password  ", digest: "recipe")
        #expect(reply.warning == "Service unreachable.")
        let request = try #require(server.requests.first)
        #expect(server.requests.count == 1)
        #expect(request.method == "POST")
        #expect(request.path == "/app/v1/keys/example/login")
        #expect(request.url.query == nil)
        #expect(request.json as? [String: String] == [
            "name": "petshop", "username": "operator", "password": "  sample password  ", "digest": "recipe",
        ])
    }

    @Test func instanceLoginCodeSendsExactBodies() async throws {
        let server = StubServer { _ in .json(200, #"{"keys":[]}"#) }

        _ = try await server.client.sendInstanceLoginCode("example", name: "lightbulb")
        _ = try await server.client.enterInstanceLoginCode("example", name: "lightbulb", code: "0A-234")

        let requests = server.requests
        try #require(requests.count == 2)
        #expect(requests.allSatisfy {
            $0.method == "POST" && $0.path == "/app/v1/keys/example/code" && $0.url.query == nil
        })
        #expect(requests[0].json as? [String: String] == ["name": "lightbulb"])
        #expect(requests[1].json as? [String: String] == ["name": "lightbulb", "code": "0A-234"])
    }

    @Test func instanceKeysListSetReplaceAndDeleteSendExactPathsAndBodies() async throws {
        let server = StubServer { request in
            switch (request.method, request.path) {
            case ("GET", "/app/v1/keys/wisp"):
                return .json(200, Self.fixture("instance-keys"))
            case ("POST", "/app/v1/keys/wisp"):
                if request.json?["replace"] as? Bool != true, request.json?["name"] as? String == "github" {
                    return .json(409, #"{"error":{"code":"exists","message":"A key named github already exists."}}"#)
                }
                return .json(200, Self.fixture("instance-keys"))
            case ("POST", "/app/v1/keys/wisp/delete"):
                if request.json?["name"] as? String == "missing" {
                    return .json(404, #"{"error":{"code":"not_found","message":"No key named missing."}}"#)
                }
                return .json(200, #"{"keys":[]}"#)
            default:
                return .json(404, #"{"error":{"code":"not_found","message":"no"}}"#)
            }
        }

        let listed = try await server.client.instanceKeys("wisp")
        #expect(listed.keys.map(\.name) == ["drive", "github"])

        let conflict = await #expect(throws: APIError.self) {
            _ = try await server.client.setInstanceKey("wisp", name: "github", value: "ghp_secret_123",
                                                       hosts: ["api.github.com"])
        }
        #expect(conflict?.status == 409)
        #expect(conflict?.code == "exists")

        let replaced = try await server.client.setInstanceKey("wisp", name: "github", value: "ghp_secret_456",
                                                              hosts: ["https://api.github.com/x"],
                                                              header: "X-Api-Key", scheme: "", replace: true)
        #expect(replaced.keys.count == 2)

        let deleted = try await server.client.deleteInstanceKey("wisp", name: "github")
        #expect(deleted.keys.isEmpty)

        let missing = await #expect(throws: APIError.self) {
            _ = try await server.client.deleteInstanceKey("wisp", name: "missing")
        }
        #expect(missing?.status == 404)
        #expect(missing?.code == "not_found")

        let requests = server.requests
        #expect(requests.map { "\($0.method) \($0.path)" } == [
            "GET /app/v1/keys/wisp",
            "POST /app/v1/keys/wisp",
            "POST /app/v1/keys/wisp",
            "POST /app/v1/keys/wisp/delete",
            "POST /app/v1/keys/wisp/delete",
        ])
        #expect(!requests[1].url.absoluteString.contains("ghp_secret_123"))
        #expect(NSDictionary(dictionary: requests[1].json ?? [:]) == NSDictionary(dictionary: [
            "name": "github", "value": "ghp_secret_123", "hosts": ["api.github.com"],
        ]))
        #expect(NSDictionary(dictionary: requests[2].json ?? [:]) == NSDictionary(dictionary: [
            "name": "github", "value": "ghp_secret_456", "hosts": ["https://api.github.com/x"],
            "header": "X-Api-Key", "scheme": "", "replace": true,
        ]))
        #expect(requests[3].json as? [String: String] == ["name": "github"])
    }

    @Test func instanceAccountRevealAndChangeSendExactPathsBodiesAndNeverCache() async throws {
        let secretValue = "Ex4mple-S1tter!9876"
        let rotatedValue = "R0tated-S1tter!4321"
        let folder = FileManager.default.temporaryDirectory.appending(path: "shaft-account-cache-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: folder) }
        let cache = ResponseCache(directory: folder)
        let server = StubServer { request in
            switch (request.method, request.path) {
            case ("POST", "/app/v1/keys/wisp/reveal"):
                if request.json?["name"] as? String == "missing" {
                    return .json(404, #"{"error":{"code":"not_found","message":"No account named missing."}}"#)
                }
                return .json(200, #"{"name":"sitter","username":"operator@example.com","password":"\#(secretValue)"}"#,
                             headers: ["Cache-Control": "no-store"])
            case ("POST", "/app/v1/keys/wisp/account"):
                return .json(200, #"""
                    {"keys":[{"name":"sitter","kind":"account","hosts":["sitter.example"],
                              "address":"new@sitter.example","account":{"state":"registered"}}]}
                    """#)
            default:
                return .json(404, #"{"error":{"code":"not_found","message":"no"}}"#)
            }
        }
        let client = APIClient(credential: server.credential, session: server.session, cache: cache)

        let revealed = try await client.revealInstanceAccount("wisp", name: "sitter")
        #expect(revealed == InstanceAccountSecret(name: "sitter", username: "operator@example.com", password: secretValue))

        let missing = await #expect(throws: APIError.self) {
            _ = try await client.revealInstanceAccount("wisp", name: "missing")
        }
        #expect(missing?.status == 404 && missing?.code == "not_found")

        let renamed = try await client.changeInstanceAccount("wisp", name: "sitter", username: "new@sitter.example")
        #expect(renamed.keys.first?.account?.state == "registered")
        _ = try await client.changeInstanceAccount("wisp", name: "sitter", password: rotatedValue)
        _ = try await client.changeInstanceAccount("wisp", name: "sitter", username: "both@sitter.example",
                                                   password: rotatedValue)

        let requests = server.requests
        #expect(requests.map { "\($0.method) \($0.path)" } == [
            "POST /app/v1/keys/wisp/reveal",
            "POST /app/v1/keys/wisp/reveal",
            "POST /app/v1/keys/wisp/account",
            "POST /app/v1/keys/wisp/account",
            "POST /app/v1/keys/wisp/account",
        ])
        #expect(requests.allSatisfy { $0.header("Cache-Control") == "no-store" && $0.url.query == nil })
        #expect(requests[0].json as? [String: String] == ["name": "sitter"])
        #expect(requests[2].json as? [String: String] == ["name": "sitter", "username": "new@sitter.example"])
        #expect(requests[3].json as? [String: String] == ["name": "sitter", "password": rotatedValue])
        #expect(requests[4].json as? [String: String] == [
            "name": "sitter", "username": "both@sitter.example", "password": rotatedValue,
        ])
        #expect(!requests[3].url.absoluteString.contains(rotatedValue))

        let cachedFiles = (try? FileManager.default.contentsOfDirectory(at: folder, includingPropertiesForKeys: nil)) ?? []
        #expect(cachedFiles.isEmpty)
    }

    @Test func standingOrdersListAddAndDropSendExactPathsAndBodies() async throws {
        let activeJSON = #"""
        {
          "orders": [
            {
              "id": "o1",
              "text": "Keep summaries short.",
              "by": "operator",
              "added_at": "2026-12-10T09:15:00+01:00",
              "refusals": 0,
              "dropped_at": null,
              "dropped_by": null,
              "asked": "",
              "replaced_by": null
            }
          ],
          "dropped": [],
          "max_text": 1000,
          "max_orders": 40
        }
        """#
        let droppedJSON = #"""
        {
          "orders": [],
          "dropped": [
            {
              "id": "o1",
              "text": "Keep summaries short.",
              "by": "operator",
              "added_at": "2026-12-10T09:15:00+01:00",
              "refusals": 0,
              "dropped_at": "2026-12-11T10:00:00+01:00",
              "dropped_by": "operator",
              "asked": "",
              "replaced_by": null
            }
          ],
          "max_text": 1000,
          "max_orders": 40
        }
        """#
        let server = StubServer { request in
            switch (request.method, request.path) {
            case ("GET", "/app/v1/orders/wisp"):
                return .json(200, activeJSON)
            case ("POST", "/app/v1/orders/wisp"):
                if request.json?["text"] as? String == "limit" {
                    return .json(409, #"{"error":{"code":"refused","message":"Maximum standing orders reached."}}"#)
                }
                return .json(200, activeJSON)
            case ("POST", "/app/v1/orders/wisp/drop"):
                switch request.json?["id"] as? String {
                case "o99":
                    return .json(404, #"{"error":{"code":"not_found","message":"No standing order o99."}}"#)
                case "o2":
                    return .json(409, #"{"error":{"code":"refused","message":"Standing order o2 was already dropped."}}"#)
                default:
                    return .json(200, droppedJSON)
                }
            default:
                return .json(404, #"{"error":{"code":"not_found","message":"no"}}"#)
            }
        }

        let listed = try await server.client.orders("wisp")
        #expect(listed.orders.map(\.id) == ["o1"])
        #expect(listed.maxText == 1000)
        #expect(listed.maxOrders == 40)

        let added = try await server.client.addOrder("wisp", text: "Line one\nLine two")
        #expect(added.orders.count == 1)

        let limit = await #expect(throws: APIError.self) {
            _ = try await server.client.addOrder("wisp", text: "limit")
        }
        #expect(limit?.status == 409 && limit?.code == "refused")

        let dropped = try await server.client.dropOrder("wisp", id: "o1")
        #expect(dropped.orders.isEmpty)
        #expect(dropped.dropped.map(\.id) == ["o1"])

        let missing = await #expect(throws: APIError.self) {
            _ = try await server.client.dropOrder("wisp", id: "o99")
        }
        #expect(missing?.status == 404 && missing?.code == "not_found")

        let already = await #expect(throws: APIError.self) {
            _ = try await server.client.dropOrder("wisp", id: "o2")
        }
        #expect(already?.status == 409 && already?.code == "refused")

        let requests = server.requests
        #expect(requests.map { "\($0.method) \($0.path)" } == [
            "GET /app/v1/orders/wisp",
            "POST /app/v1/orders/wisp",
            "POST /app/v1/orders/wisp",
            "POST /app/v1/orders/wisp/drop",
            "POST /app/v1/orders/wisp/drop",
            "POST /app/v1/orders/wisp/drop",
        ])
        #expect(requests[1].json as? [String: String] == ["text": "Line one\nLine two"])
        #expect(requests[3].json as? [String: String] == ["id": "o1"])
    }

    @Test func urgentAlertsListAndCancelUseExpectedPathsAndErrors() async throws {
        let activeJSON = #"""
        {
          "alerts": [
            {
              "id": "u1",
              "event": "Parcel courier announces delivery window",
              "words": ["courier", "delivery window"],
              "asked": "Tell me at once when the courier sends the delivery window.",
              "created_at": "2026-12-23T08:00:00+01:00",
              "expires_at": "2026-12-26T08:00:00+01:00",
              "ended_at": null,
              "ended_by": null,
              "sent_count": 1,
              "last_sent_at": "2026-12-23T10:15:00+01:00"
            }
          ],
          "ended": [],
          "devices": [
            {"device": "dev-1", "name": "iphone-app", "platform": "ios", "time_sensitive": "enabled"}
          ]
        }
        """#
        let cancelledJSON = #"""
        {
          "alerts": [],
          "ended": [
            {
              "id": "u1",
              "event": "Parcel courier announces delivery window",
              "words": ["courier", "delivery window"],
              "asked": "Tell me at once when the courier sends the delivery window.",
              "created_at": "2026-12-23T08:00:00+01:00",
              "expires_at": "2026-12-26T08:00:00+01:00",
              "ended_at": "2026-12-23T11:00:00+01:00",
              "ended_by": "operator",
              "sent_count": 1,
              "last_sent_at": "2026-12-23T10:15:00+01:00"
            }
          ],
          "devices": [
            {"device": "dev-1", "name": "iphone-app", "platform": "ios", "time_sensitive": "enabled"}
          ]
        }
        """#
        let server = StubServer { request in
            switch (request.method, request.path) {
            case ("GET", "/app/v1/urgent-alerts/wisp"):
                return .json(200, activeJSON)
            case ("POST", "/app/v1/urgent-alerts/wisp/cancel"):
                switch request.json?["id"] as? String {
                case "bad":
                    return .json(400, #"{"error":{"code":"bad_request","message":"Invalid urgent alert id."}}"#)
                case "u99":
                    return .json(404, #"{"error":{"code":"not_found","message":"No urgent alert u99."}}"#)
                case "u2":
                    return .json(409, #"{"error":{"code":"refused","message":"Urgent alert u2 has already ended."}}"#)
                default:
                    return .json(200, cancelledJSON)
                }
            default:
                return .json(404, #"{"error":{"code":"not_found","message":"no"}}"#)
            }
        }

        let listed = try await server.client.urgentAlerts("wisp")
        #expect(listed.alerts.map(\.id) == ["u1"])
        #expect(listed.alerts[0].words == ["courier", "delivery window"])
        #expect(listed.alerts[0].sentCount == 1)
        #expect(listed.devices == [.init(device: "dev-1", name: "iphone-app", platform: "ios", timeSensitive: "enabled")])

        let cancelled = try await server.client.cancelUrgentAlert("wisp", id: "u1")
        #expect(cancelled.alerts.isEmpty)
        #expect(cancelled.ended.map(\.id) == ["u1"])
        #expect(cancelled.ended[0].endedBy == "operator")

        let bad = await #expect(throws: APIError.self) {
            _ = try await server.client.cancelUrgentAlert("wisp", id: "bad")
        }
        #expect(bad?.status == 400 && bad?.code == "bad_request")

        let missing = await #expect(throws: APIError.self) {
            _ = try await server.client.cancelUrgentAlert("wisp", id: "u99")
        }
        #expect(missing?.status == 404 && missing?.code == "not_found")

        let already = await #expect(throws: APIError.self) {
            _ = try await server.client.cancelUrgentAlert("wisp", id: "u2")
        }
        #expect(already?.status == 409 && already?.code == "refused")

        let requests = server.requests
        #expect(requests.map { "\($0.method) \($0.path)" } == [
            "GET /app/v1/urgent-alerts/wisp",
            "POST /app/v1/urgent-alerts/wisp/cancel",
            "POST /app/v1/urgent-alerts/wisp/cancel",
            "POST /app/v1/urgent-alerts/wisp/cancel",
            "POST /app/v1/urgent-alerts/wisp/cancel",
        ])
        #expect(requests[1].json as? [String: String] == ["id": "u1"])
    }
}
