import Foundation
import Testing
@testable import SHAFTKit

/// Every JSON fixture decodes into the Kit's models, and the models keep every field the fixture has.
///
/// The fixtures are written by the server's own serialiser (docs/app-api.md §13.5) in
/// `supervisor/tests/app_api_fixtures/`, or `$SHAFT_APP_API_FIXTURES` when set.
/// A fixture is matched to its model by its shape (its top-level keys), so a new one needs no code here. A fixture
/// that matches no model fails: either the contract grew or the fixture is not an /app/v1 answer.
struct FixtureTests {
    @Test func documentFavoritesDecodeFromCurrentAndOlderServers() throws {
        let decoder = SHAFTJSON.decoder()
        let list = try decoder.decode(DocsList.self, from: DecodingTests.fixture("docs"))
        let ledger = try #require(list.docs.first { $0.path == "ledger.md" })
        #expect(ledger.favorite && ledger.favoriteSupported)
        let report = try #require(list.docs.first { $0.path == "reports/october.md" })
        #expect(!report.favorite && report.favoriteSupported)
        let old = try decoder.decode(DocEntry.self, from: Data(
            #"{"path":"old.md","bytes":3,"mtime":"2026-11-03T14:00:00+01:00","sha":"x","too_big":false,"open_comments":0,"in_chat":false}"#.utf8))
        #expect(!old.favorite && !old.favoriteSupported)
        for entry in [ledger, report, old] {
            #expect(try decoder.decode(DocEntry.self, from: SHAFTJSON.encoder().encode(entry)) == entry)
        }
    }

    @Test func artifactsAndPageDecodeFromServerFixtures() throws {
        let decoder = SHAFTJSON.decoder()
        let list = try decoder.decode(ArtifactsList.self, from: DecodingTests.fixture("artifacts"))
        let page = try decoder.decode(ArtifactPage.self, from: DecodingTests.fixture("artifact-page"))
        let entry = try #require(list.artifacts.first)
        #expect(list.dir == "notes/artifacts")
        #expect(entry.id == "ledger-board")
        #expect(entry.mtime == SHAFTJSON.parseStamp("2026-11-03T14:00:00+01:00"))
        #expect(page.slug == entry.slug)
        #expect(page.version == entry.version)
        #expect(page.html.contains("window.SHAFT_DATA"))
    }

    /// Pins (§10.9): the server's answer to a pin, and the listing that marks the artifact pinned, as the apps decode
    /// them; a server before pins sends neither field, and the apps then offer no Pin.
    @Test func pinsDecodeFromServerFixtures() throws {
        let decoder = SHAFTJSON.decoder()
        let pins = try decoder.decode(PinsResponse.self, from: DecodingTests.fixture("pin")).pins
        #expect(pins == [SidebarPin(instance: "wisp", slug: "ledger-board", title: "Ledger board",
                                        version: "f6dd107703c46bee")])
        #expect(pins.first?.id == "wisp/ledger-board")
        let list = try decoder.decode(ArtifactsList.self, from: DecodingTests.fixture("artifacts"))
        #expect(list.artifacts.first?.pinned == true)
        let listed = try decoder.decode(InstancesResponse.self, from: DecodingTests.fixture("instances"))
        #expect(listed.pins == [])
        let old = try decoder.decode(InstancesResponse.self, from: Data(#"{"instances": [], "badge": 0}"#.utf8))
        #expect(old.pins == nil)
    }

    /// Document pins (§10.5.2): `sidebar_pins` holds the artifacts and the documents in one order, `pins` the artifacts
    /// alone for apps before them; a server before document pins sends no `sidebar_pins`, and documents offer no Pin.
    @Test func documentPinsDecodeFromServerFixtures() throws {
        let decoder = SHAFTJSON.decoder()
        let answer = try decoder.decode(PinsResponse.self, from: DecodingTests.fixture("pin"))
        let october = SidebarPin(instance: "wisp", document: "reports/october.md")
        #expect(answer.shown.map(\.id) == ["wisp/ledger-board", october.id])
        #expect(answer.shown.map(\.version.count) == [16, 64] && answer.shown.allSatisfy(\.changed))
        #expect(answer.shown.last?.kind == .document && answer.shown.last?.title == "october.md")
        #expect(october.id == "wisp/doc:reports/october.md")
        #expect(answer.pins.map(\.kind) == [.artifact])
        let listed = try decoder.decode(InstancesResponse.self, from: DecodingTests.fixture("instances"))
        #expect(listed.sidebarPins == [])
        let before = try decoder.decode(PinsResponse.self, from: Data(#"{"pins": []}"#.utf8))
        #expect(before.sidebarPins == nil)
    }

    /// The sidebar's Meetings marks come with the chat list; a server before them sends none, and the row shows none.
    @Test func theChatListCarriesTheMeetingMarks() throws {
        let decoder = SHAFTJSON.decoder()
        let listed = try decoder.decode(InstancesResponse.self, from: DecodingTests.fixture("instances"))
        #expect(listed.meetings == MeetingCounts(processing: 0, unfiled: 0, waiting: 0))
        let marked = try decoder.decode(InstancesResponse.self, from: Data(
            #"{"instances": [], "badge": 0, "meetings": {"processing": 2, "unfiled": 1}}"#.utf8))
        #expect(marked.meetings == MeetingCounts(processing: 2, unfiled: 1))
        let waiting = try decoder.decode(InstancesResponse.self, from: Data(
            #"{"instances": [], "badge": 0, "meetings": {"processing": 2, "unfiled": 1, "waiting": 3}}"#.utf8))
        #expect(waiting.meetings == MeetingCounts(processing: 2, unfiled: 1, waiting: 3))
        let old = try decoder.decode(InstancesResponse.self, from: Data(#"{"instances": [], "badge": 0}"#.utf8))
        #expect(old.meetings == nil)
    }

    @Test func aClearedFeedStartsWithTheClearMarker() throws {
        let feed = try SHAFTJSON.decoder().decode(Feed.self, from: DecodingTests.fixture("cleared"))
        let content = try #require(feed.content)
        guard case .cleared(let item) = try #require(content.items.first) else {
            Issue.record("Missing clear marker"); return
        }
        #expect(item.key == "cleared-0")
        let cleared = try #require(content.chat?.cleared)
        #expect(item.ts == cleared)
        #expect(content.canClear == true)
        for item in content.items {
            if case .unknown(let key, let type) = item {
                Issue.record("Unknown item \(key) of type \(type)")
            }
        }
    }

    @Test func chatInfoFromBeforeClearStillDecodes() throws {
        let data = Data(#"{"id":"web-0000000000000001","title":"Example","state":"idle","created":"2026-11-03T13:58:40+01:00","ended":null}"#.utf8)
        let chat = try SHAFTJSON.decoder().decode(ChatInfo.self, from: data)
        #expect(chat.id == "web-0000000000000001")
        #expect(chat.cleared == nil)
    }

    @Test func pausedInstancesDecodeWithDatesAndAreOptionalForOlderServers() throws {
        let current = Data(#"{"instances":[],"badge":0,"paused":[{"name":"example","since":"2026-11-03T14:02:11+01:00"},{"name":"other","since":null}]}"#.utf8)
        let answer = try SHAFTJSON.decoder().decode(InstancesResponse.self, from: current)
        let paused = try #require(answer.paused)
        #expect(paused.map(\.name) == ["example", "other"])
        #expect(paused[0].since == SHAFTJSON.parseStamp("2026-11-03T14:02:11+01:00"))
        #expect(paused[1].since == nil)
        let old = try SHAFTJSON.decoder().decode(InstancesResponse.self, from: Data(#"{"instances":[],"badge":0}"#.utf8))
        #expect(old.paused == nil)
    }

    @Test func sentIdentityUsesTheServerShapeAndIsOptionalForOlderServers() throws {
        let fixture = try #require(JSONSerialization.jsonObject(with: DecodingTests.fixture("sent")) as? [String: Any])
        let items = try #require(fixture["items"] as? [[String: Any]])
        var sent = try #require(items.first { $0["type"] as? String == "sent" })
        #expect(sent["read"] is Bool)
        #expect(sent["kind"] is String)
        let identity = try #require(sent["file"] as? String)
        let current = try SHAFTJSON.decoder().decode(SentItem.self, from: JSONSerialization.data(withJSONObject: sent))
        #expect(current.file == identity)
        sent.removeValue(forKey: "file")
        let old = try SHAFTJSON.decoder().decode(SentItem.self, from: JSONSerialization.data(withJSONObject: sent))
        #expect(old.file == nil)
    }

    /// A thread's feed carries its cycle's answer to work queued there, marked `from_cycle`; what it sent otherwise is
    /// not marked and names no thread.
    @Test func aCyclesAnswerInItsThreadIsMarkedFromCycle() throws {
        let feed = try SHAFTJSON.decoder().decode(Feed.self, from: DecodingTests.fixture("sent"))
        let sent = (feed.content?.items ?? []).compactMap { item -> SentItem? in
            if case .sent(let message) = item { return message }
            return nil
        }
        let last = try #require(sent.last)
        #expect(last.fromCycle)
        #expect(last.re == nil)
        #expect(last.text == "March reconciles: 3 lines moved.")
        #expect(sent.dropLast().count >= 1)
        #expect(sent.dropLast().allSatisfy { !$0.fromCycle && $0.re == nil })
    }

    /// The From feed (`chat` null) carries an answer for a thread that had ended, linked to it by `re`.
    @Test func anAnswerForAnEndedThreadInFromNamesIt() throws {
        let feed = try SHAFTJSON.decoder().decode(Feed.self, from: DecodingTests.fixture("from"))
        let content = try #require(feed.content)
        #expect(content.chat == nil)
        guard case .sent(let answer) = try #require(content.items.first) else {
            Issue.record("from.json's first item is not a sent message"); return
        }
        #expect(answer.re == ThreadLink(cid: "web-00000000000000e1", title: "Fees"))
        #expect(answer.fromCycle == false)
        #expect(ChatRef.earlier(try #require(answer.re).cid).cid == "web-00000000000000e1")
    }

    /// A server before thread replies sends neither `from_cycle` nor `re`: the message is not from a cycle and names
    /// no thread, rather than failing the whole feed.
    @Test func aSentItemFromAServerBeforeThreadRepliesDecodes() throws {
        let fixture = try #require(JSONSerialization.jsonObject(with: DecodingTests.fixture("from")) as? [String: Any])
        let items = try #require(fixture["items"] as? [[String: Any]])
        var sent = try #require(items.first { $0["type"] as? String == "sent" })
        sent.removeValue(forKey: "from_cycle")
        sent.removeValue(forKey: "re")
        let old = try SHAFTJSON.decoder().decode(FeedItem.self, from: JSONSerialization.data(withJSONObject: sent))
        guard case .sent(let message) = old else { Issue.record("not decoded as sent"); return }
        #expect(message.fromCycle == false)
        #expect(message.re == nil)
        // And `re: null`, as a current server sends it outside From.
        sent["re"] = NSNull()
        sent["from_cycle"] = true
        let current = try SHAFTJSON.decoder().decode(SentItem.self, from: JSONSerialization.data(withJSONObject: sent))
        #expect(current.fromCycle)
        #expect(current.re == nil)
    }

    static var fixtureDirectory: URL {
        if let folder = ProcessInfo.processInfo.environment["SHAFT_APP_API_FIXTURES"] {
            return URL(filePath: folder)
        }
        let repo = URL(filePath: #filePath)
            .deletingLastPathComponent()  // SHAFTKitTests
            .deletingLastPathComponent()  // Tests
            .deletingLastPathComponent()  // SHAFTKit
            .deletingLastPathComponent()  // Packages
            .deletingLastPathComponent()  // shaft
            .deletingLastPathComponent()  // apps
            .deletingLastPathComponent()  // repository
        return repo.appending(path: "supervisor/tests/app_api_fixtures")
    }

    static func fixtureFiles() -> [URL] {
        ((try? FileManager.default.contentsOfDirectory(at: fixtureDirectory, includingPropertiesForKeys: nil)) ?? [])
            .filter { $0.pathExtension == "json" }
            .sorted { $0.lastPathComponent < $1.lastPathComponent }
    }

    @Test func theServerFixturesAreThere() {
        let names = Set(Self.fixtureFiles().map(\.lastPathComponent))
        for name in ["idle", "failed", "live", "live-partial", "queued", "quotes", "attachments", "sent", "feedback",
                     "earlier", "ended", "cleared", "instances", "docs", "doc-comments", "doc-versions", "doc-version",
                     "push-latest", "errors", "pair", "chats",
                     "send", "feedback-response", "retried", "plan", "cycles", "cycle", "stream", "from",
                     "setup-instance", "setup-drives", "setup-provider", "setup-check", "setup-autonomy", "setup-hello",
                     "setup-errors", "setup-telegram-pair", "setup-secrets", "setup-models", "instance-delete",
                     "instance-keys", "access", "google-labels", "google-calendars", "version", "changelog",
                     "server-restart", "work", "work-detail", "waiting"] {
            #expect(names.contains("\(name).json"), "missing fixture \(name)")
        }
    }

    @Test func instanceKeysDecodeFromServerFixtureAndTolerateMissingDefaults() throws {
        let decoder = SHAFTJSON.decoder()
        let listed = try decoder.decode(InstanceKeys.self, from: DecodingTests.fixture("instance-keys"))
        #expect(listed.keys.map(\.name) == ["drive", "github"])
        #expect(listed.keys[0].isGoogle)
        #expect(listed.keys[0].address == "assistant@example.com")
        #expect(listed.keys[0].hosts == ["docs.googleapis.com", "www.googleapis.com"])
        #expect(listed.keys[0].created == "2026-10-19T17:43:55")
        #expect(!listed.keys[1].isGoogle)
        #expect(listed.keys[1].address == nil)
        #expect(listed.keys[1].header == "Authorization")
        #expect(listed.keys[1].scheme == "Bearer")
        #expect(listed.keys.allSatisfy { !$0.isLogin && $0.login == nil })
        #expect(listed.warning == nil)

        let minimal = try decoder.decode(InstanceKeys.self, from: Data(#"{"keys":[{"name":"custom"}]}"#.utf8))
        let key = try #require(minimal.keys.first)
        #expect(key == InstanceKey(name: "custom", kind: "key", hosts: [], header: "Authorization",
                                   scheme: "Bearer", address: nil, created: nil))
    }

    @Test func instanceLoginDecodesMetadataAndPreservesAnUnknownState() throws {
        let decoder = SHAFTJSON.decoder()
        let payload = Data(#"""
        {"keys":[
          {"name":"petshop","kind":"login","address":"operator","login":{
            "state":"changed","needs":["username","password"],"uses":["user name, as typed","password, MD5"],
            "digest":"recipe","hosts":["api.petshop.example"],"url":"https://api.petshop.example/user/login",
            "problem":"Previous sign-in failed."
          }},
          {"name":"future","kind":"login","login":{
            "state":"future","needs":["password"],"uses":[],"digest":"future-recipe","hosts":[]
          }},
          {"name":"ordinary","login":null}
        ],"warning":"Service unreachable."}
        """#.utf8)
        let listed = try decoder.decode(InstanceKeys.self, from: payload)
        let row = listed.keys[0]
        let login = try #require(row.login)
        #expect(row.isLogin)
        #expect(row.address == "operator")
        #expect(login.state == "changed")
        #expect(login.needs == ["username", "password"])
        #expect(login.uses == ["user name, as typed", "password, MD5"])
        #expect(login.digest == "recipe")
        #expect(login.hosts == ["api.petshop.example"])
        #expect(login.url == "https://api.petshop.example/user/login")
        #expect(login.problem == "Previous sign-in failed.")
        #expect(login.cloud == nil)
        #expect(login.code == nil)
        #expect(listed.keys[1].login?.state == "future")
        #expect(listed.keys[1].login?.url == nil)
        #expect(listed.keys[1].login?.problem == nil)
        #expect(listed.keys[2].login == nil)
        #expect(listed.warning == "Service unreachable.")
    }

    @Test func instanceLoginCodeDecodesAndKeepsRowsWhenNullOrMalformed() throws {
        let payload = Data(#"""
        {"keys":[
          {"name":"lightbulb","kind":"login","login":{
            "state":"code","needs":["username"],"uses":[],"digest":"recipe","hosts":["api.lightbulb.example"],
            "code":{"sends":true,"sent":false},"problem":"No code could be sent."
          }},
          {"name":"null-code","kind":"login","login":{
            "state":"ready","needs":[],"uses":[],"digest":"recipe","hosts":[],"code":null
          }},
          {"name":"malformed-code","kind":"login","login":{
            "state":"code","needs":[],"uses":[],"digest":"recipe","hosts":[],"code":{"sends":true,"sent":"yes"}
          }}
        ]}
        """#.utf8)
        let decoder = SHAFTJSON.decoder()
        let listed = try decoder.decode(InstanceKeys.self, from: payload)
        #expect(listed.keys.map(\.name) == ["lightbulb", "null-code", "malformed-code"])
        let login = try #require(listed.keys.first?.login)
        #expect(login.state == "code")
        #expect(login.needs == ["username"])
        #expect(login.problem == "No code could be sent.")
        #expect(login.code?.sends == true)
        #expect(login.code?.sent == false)
        #expect(listed.keys[1].login?.state == "ready")
        #expect(listed.keys[1].login?.code == nil)
        #expect(listed.keys[2].login?.state == "code")
        #expect(listed.keys[2].login?.code == nil)
        let encoded = try SHAFTJSON.encoder().encode(listed)
        #expect(try decoder.decode(InstanceKeys.self, from: encoded) == listed)
    }

    @Test func instanceLoginDecodesCloudAndKeepsLoginWhenCloudIsMalformed() throws {
        let payload = Data(#"""
        {"keys":[
          {"name":"roverbot","kind":"login","login":{
            "state":"ready","needs":[],"uses":[],"digest":"recipe","hosts":["api.example.com"],
            "cloud":{"servers":["mqtt.example.com:8883"],"wire":["publishes to a/‹device›"],
              "actions":[{"name":"status","kind":"read","about":"State and battery","sends":"{\"method\": \"report\"}","unsure":true}],
              "devices":[{"id":"abc","name":"Kitchen robot","allowed":true}],"commands":false}
          }},
          {"name":"malformed","kind":"login","login":{
            "state":"waiting","needs":["password"],"uses":[],"digest":"other","hosts":[],"cloud":{"devices":false}
          }}
        ]}
        """#.utf8)
        let listed = try SHAFTJSON.decoder().decode(InstanceKeys.self, from: payload)
        let cloud = try #require(listed.keys[0].login?.cloud)
        #expect(cloud.servers == ["mqtt.example.com:8883"])
        #expect(cloud.wire == ["publishes to a/‹device›"])
        let action = try #require(cloud.actions.first)
        #expect(action.name == "status")
        #expect(action.kind == "read")
        #expect(action.about == "State and battery")
        #expect(action.sends == #"{"method": "report"}"#)
        #expect(action.unsure)
        let device = try #require(cloud.devices.first)
        #expect(device.id == "abc")
        #expect(device.name == "Kitchen robot")
        #expect(device.allowed)
        #expect(!cloud.commands)
        #expect(listed.keys[1].login?.state == "waiting")
        #expect(listed.keys[1].login?.cloud == nil)
        #expect(listed.keys[1].login?.digest == "")   // it cannot be approved unseen
        let encoded = try SHAFTJSON.encoder().encode(listed)
        #expect(try SHAFTJSON.decoder().decode(InstanceKeys.self, from: encoded) == listed)
    }

    @Test func instanceAccountDecodesTolerantlyAndRedactsSecret() throws {
        let payload = Data(#"""
        {"keys":[
          {"name":"sitter","kind":"account","hosts":["sitter.example"],"address":"operator@example.com",
           "created":"2026-12-28T16:20:00","account":{"state":"registered"}},
          {"name":"future-account","kind":"account","hosts":["future.example"],"address":"op@future.example",
           "account":{"state":"future-state"}},
          {"name":"odd-account","kind":"account","hosts":["odd.example"],"address":"op@odd.example",
           "account":{"state":123}},
          {"name":"linked-login","kind":"login","login":{
            "state":"waiting","needs":[],"uses":["user name, as typed","password, as typed"],
            "digest":"recipe","hosts":["api.sitter.example"],"account":"sitter"
          }},
          {"name":"odd-login-account","kind":"login","login":{
            "state":"waiting","needs":[],"uses":[],"digest":"recipe","hosts":[],"account":42
          }}
        ]}
        """#.utf8)
        let decoder = SHAFTJSON.decoder()
        let listed = try decoder.decode(InstanceKeys.self, from: payload)
        #expect(listed.keys.map(\.name) == [
            "sitter", "future-account", "odd-account", "linked-login", "odd-login-account",
        ])

        let sitter = listed.keys[0]
        #expect(sitter.isAccount && !sitter.isLogin && !sitter.isGoogle)
        #expect(sitter.hosts == ["sitter.example"])
        #expect(sitter.address == "operator@example.com")
        #expect(sitter.account == InstanceKeyAccount(state: "registered"))

        #expect(listed.keys[1].account == InstanceKeyAccount(state: "future-state"))
        #expect(listed.keys[2].isAccount && listed.keys[2].account == nil)
        #expect(listed.keys[3].login?.account == "sitter")
        #expect(listed.keys[4].login?.account == nil)

        let encoded = try SHAFTJSON.encoder().encode(listed)
        #expect(try decoder.decode(InstanceKeys.self, from: encoded) == listed)

        let secretJSON = Data(#"{"name":"sitter","username":"operator@example.com","password":"Ex4mple-S1tter!9876"}"#.utf8)
        let secret = try decoder.decode(InstanceAccountSecret.self, from: secretJSON)
        #expect(secret.name == "sitter")
        #expect(secret.username == "operator@example.com")
        #expect(secret.password == "Ex4mple-S1tter!9876")
        #expect(!String(describing: secret).contains("Ex4mple-S1tter!9876"))
        #expect(!String(reflecting: secret).contains("Ex4mple-S1tter!9876"))
        #expect(!String(describing: secret).contains("operator@example.com"))
        let erased: Any = secret
        #expect(!(erased is any Encodable))
    }

    @Test func standingOrdersDecodeAndTolerateOptionalAndUnknownFields() throws {
        let decoder = SHAFTJSON.decoder()
        let full = Data(#"""
        {
          "orders": [
            {
              "id": "o28",
              "text": "Never send external mail without confirmation.\nCheck recipients twice.",
              "by": "operator",
              "added_at": "2026-12-10T09:15:00+01:00",
              "refusals": 2,
              "dropped_at": null,
              "dropped_by": null,
              "asked": "",
              "replaced_by": null,
              "future_field": {"ignored": true}
            },
            {
              "id": "o31",
              "text": "Keep weekly summaries under one page.",
              "by": "instance",
              "added_at": "2026-12-18T14:30:00+01:00",
              "refusals": 0,
              "dropped_at": null,
              "dropped_by": null,
              "asked": "",
              "replaced_by": null
            }
          ],
          "dropped": [
            {
              "id": "o30",
              "text": "Ask before opening a thread for calendar events.",
              "by": "operator",
              "added_at": "2026-12-04T11:00:00+01:00",
              "refusals": 1,
              "dropped_at": "2026-12-21T16:45:00+01:00",
              "dropped_by": "instance",
              "asked": "Stop asking me before opening threads for calendar events.",
              "replaced_by": null
            },
            {
              "id": "o29",
              "text": "Write weekly summaries on Monday morning.",
              "by": "operator",
              "added_at": "2026-11-27T08:00:00+01:00",
              "refusals": 0,
              "dropped_at": "2026-12-18T14:30:00+01:00",
              "dropped_by": "operator",
              "asked": "",
              "replaced_by": "o31"
            }
          ],
          "max_text": 1000,
          "max_orders": 40,
          "extra_top_level": 123
        }
        """#.utf8)
        let decoded = try decoder.decode(StandingOrders.self, from: full)
        #expect(decoded.maxText == 1000)
        #expect(decoded.maxOrders == 40)
        #expect(decoded.orders.map(\.id) == ["o28", "o31"])
        #expect(decoded.orders[0].text == "Never send external mail without confirmation.\nCheck recipients twice.")
        #expect(decoded.orders[0].by == "operator")
        #expect(decoded.orders[0].addedAt == SHAFTJSON.parseStamp("2026-12-10T09:15:00+01:00"))
        #expect(decoded.orders[0].refusals == 2)
        #expect(decoded.orders[1].by == "instance")
        #expect(decoded.dropped.map(\.id) == ["o30", "o29"])
        #expect(decoded.dropped[0].droppedBy == "instance")
        #expect(decoded.dropped[0].asked == "Stop asking me before opening threads for calendar events.")
        #expect(decoded.dropped[0].droppedAt == SHAFTJSON.parseStamp("2026-12-21T16:45:00+01:00"))
        #expect(decoded.dropped[1].replacedBy == "o31")

        // Missing optional fields and unknown `by` / `dropped_by` values decode cleanly without crashing.
        let minimal = Data(#"""
        {
          "orders": [{"id": "o1", "text": "Keep it short", "by": "future_source"}],
          "dropped": [{"id": "o2", "text": "Old rule", "dropped_by": "future_dropper", "asked": null}]
        }
        """#.utf8)
        let partial = try decoder.decode(StandingOrders.self, from: minimal)
        #expect(partial.maxText == 1000)
        #expect(partial.maxOrders == 40)
        #expect(partial.orders == [StandingOrder(id: "o1", text: "Keep it short", by: "future_source")])
        #expect(partial.dropped == [StandingOrder(id: "o2", text: "Old rule", by: "operator",
                                                  droppedBy: "future_dropper", asked: "")])
    }

    @Test func urgentAlertsDecodeAndTolerateOptionalAndUnknownFields() throws {
        let decoder = SHAFTJSON.decoder()
        let full = Data(#"""
        {
          "alerts": [
            {
              "id": "u4",
              "event": "Parcel courier announces delivery window",
              "words": ["courier", "delivery window"],
              "asked": "Tell me at once when the courier sends the delivery window.",
              "created_at": "2026-12-23T08:00:00+01:00",
              "expires_at": "2026-12-26T08:00:00+01:00",
              "ended_at": null,
              "ended_by": null,
              "sent_count": 1,
              "last_sent_at": "2026-12-23T10:15:00+01:00",
              "future_field": true
            }
          ],
          "ended": [
            {
              "id": "u2",
              "event": "Printer technician confirms arrival time",
              "words": ["technician", "arrival"],
              "asked": "Ping me urgently as soon as the technician confirms.",
              "created_at": "2026-12-18T09:00:00+01:00",
              "expires_at": "2026-12-21T09:00:00+01:00",
              "ended_at": "2026-12-19T14:30:00+01:00",
              "ended_by": "instance",
              "sent_count": 1,
              "last_sent_at": "2026-12-19T14:25:00+01:00"
            }
          ],
          "devices": [
            {"device": "dev-1", "name": "iphone-app", "platform": "ios", "time_sensitive": "enabled"}
          ]
        }
        """#.utf8)
        let decoded = try decoder.decode(UrgentAlerts.self, from: full)
        #expect(decoded.alerts.map(\.id) == ["u4"])
        #expect(decoded.alerts[0].words == ["courier", "delivery window"])
        #expect(decoded.alerts[0].createdAt == SHAFTJSON.parseStamp("2026-12-23T08:00:00+01:00"))
        #expect(decoded.alerts[0].expiresAt == SHAFTJSON.parseStamp("2026-12-26T08:00:00+01:00"))
        #expect(decoded.alerts[0].lastSentAt == SHAFTJSON.parseStamp("2026-12-23T10:15:00+01:00"))
        #expect(decoded.alerts[0].sentCount == 1)
        #expect(decoded.ended.map(\.id) == ["u2"])
        #expect(decoded.ended[0].endedBy == "instance")
        #expect(decoded.ended[0].endedAt == SHAFTJSON.parseStamp("2026-12-19T14:30:00+01:00"))
        #expect(decoded.devices == [.init(device: "dev-1", name: "iphone-app", platform: "ios", timeSensitive: "enabled")])

        // Round-trip keeps every non-null field on the wire.
        let object = try #require(JSONSerialization.jsonObject(with: full) as? [String: Any])
        var strictObject = object
        var alerts = try #require(strictObject["alerts"] as? [[String: Any]])
        alerts[0].removeValue(forKey: "future_field")
        strictObject["alerts"] = alerts
        try FixtureShape.roundTrip(UrgentAlerts.self)(strictObject, "urgent-alerts")

        // Missing optional fields and unknown values still decode cleanly.
        let minimal = Data(#"""
        {
          "alerts": [{"id": "u1", "event": "Something happens"}],
          "ended": [{"id": "u0", "event": "Past event", "ended_by": "future_reason"}],
          "devices": [{"device": "d1"}]
        }
        """#.utf8)
        let partial = try decoder.decode(UrgentAlerts.self, from: minimal)
        #expect(partial.alerts == [UrgentAlert(id: "u1", event: "Something happens")])
        #expect(partial.ended == [UrgentAlert(id: "u0", event: "Past event", endedBy: "future_reason")])
        #expect(partial.devices == [.init(device: "d1", name: "", platform: "", timeSensitive: "unknown")])
    }

    @Test func claudeNotesDecodeFromAccessAndAreOptionalForOlderServers() throws {
        let data = try DecodingTests.fixture("access")
        let decoder = SHAFTJSON.decoder()
        let current = try decoder.decode(AccessResponse.self, from: data)
        #expect(current.claudeNotes == true)

        var access = try #require(JSONSerialization.jsonObject(with: data) as? [String: Any])
        access["claude_notes"] = false
        let disabled = try decoder.decode(AccessResponse.self, from: JSONSerialization.data(withJSONObject: access))
        #expect(disabled.claudeNotes == false)
        access.removeValue(forKey: "claude_notes")
        let old = try decoder.decode(AccessResponse.self, from: JSONSerialization.data(withJSONObject: access))
        #expect(old.claudeNotes == nil)
    }

    @Test func eventThreadsDecodeFromAccessAndAreOptionalForOlderServers() throws {
        let data = try DecodingTests.fixture("access")
        let decoder = SHAFTJSON.decoder()
        var access = try #require(JSONSerialization.jsonObject(with: data) as? [String: Any])
        for enabled in [true, false] {
            access["event_threads"] = enabled
            let current = try decoder.decode(AccessResponse.self, from: JSONSerialization.data(withJSONObject: access))
            #expect(current.eventThreads == enabled)
        }
        access.removeValue(forKey: "event_threads")
        let old = try decoder.decode(AccessResponse.self, from: JSONSerialization.data(withJSONObject: access))
        #expect(old.eventThreads == nil)
    }

    @Test func browserTabsDecodeFromAccessAndAreOptionalForOlderServers() throws {
        let data = try DecodingTests.fixture("access")
        var access = try #require(JSONSerialization.jsonObject(with: data) as? [String: Any])
        access["browser_tabs"] = [
            "on": true, "alone": false, "act": true, "never": ["bank.example"],
            "linked": [["browser": "Vivaldi", "version": "0.4.0", "all_sites": true, "seen": 1_800_000_000.25,
                        "outdated": false, "can_act": true]],
        ]
        let decoder = SHAFTJSON.decoder()
        let current = try decoder.decode(AccessResponse.self, from: JSONSerialization.data(withJSONObject: access))
        #expect(current.browserTabs == .init(on: true, alone: false, act: true, never: ["bank.example"], linked: [
            .init(browser: "Vivaldi", version: "0.4.0", allSites: true, seen: 1_800_000_000.25,
                  outdated: false, canAct: true),
        ]))

        // Older servers omit `act` and `can_act`: `act` defaults to false and `canAct` stays nil.
        access["browser_tabs"] = [
            "on": true, "alone": false, "never": ["bank.example"],
            "linked": [["browser": "Vivaldi", "version": "0.1.0", "all_sites": false, "seen": 1_800_000_000.25]],
        ]
        let withoutAct = try decoder.decode(AccessResponse.self, from: JSONSerialization.data(withJSONObject: access))
        #expect(withoutAct.browserTabs == .init(on: true, alone: false, act: false, never: ["bank.example"], linked: [
            .init(browser: "Vivaldi", version: "0.1.0", allSites: false, seen: 1_800_000_000.25),
        ]))
        #expect(withoutAct.browserTabs?.act == false)
        #expect(withoutAct.browserTabs?.linked.first?.canAct == nil)

        access.removeValue(forKey: "browser_tabs")
        let older = try decoder.decode(AccessResponse.self, from: JSONSerialization.data(withJSONObject: access))
        #expect(older.browserTabs == nil)
    }

    @Test func browserTabGrantsSendOnlyTheFieldsEachGrantTakes() async throws {
        let data = try DecodingTests.fixture("access")
        let response = try #require(String(data: data, encoding: .utf8))
        let server = StubServer { _ in .json(200, response) }
        let requests: [(AccessGrant, [String: String])] = [
            (.browserTabs(on: true), ["grant": "browser_tabs", "action": "grant"]),
            (.browserTabs(on: false), ["grant": "browser_tabs", "action": "revoke"]),
            (.browserTabsAlone(on: true), ["grant": "browser_tabs_alone", "action": "grant"]),
            (.browserTabsAlone(on: false), ["grant": "browser_tabs_alone", "action": "revoke"]),
            (.browserAct(on: true), ["grant": "browser_act", "action": "grant"]),
            (.browserAct(on: false), ["grant": "browser_act", "action": "revoke"]),
            (.browserNever("bank.example"), ["grant": "browser_never", "action": "grant", "what": "bank.example"]),
            (.browserNever("bank.example", action: "revoke"),
             ["grant": "browser_never", "action": "revoke", "what": "bank.example"]),
        ]
        for (grant, _) in requests {
            _ = try await server.client.grantAccess("example", grant)
        }
        #expect(server.requests.map(\.method) == Array(repeating: "POST", count: requests.count))
        #expect(server.requests.map(\.path) == Array(repeating: "/app/v1/access/example", count: requests.count))
        #expect(server.requests.map { $0.json as? [String: String] } == requests.map { Optional($0.1) })
    }

    @Test func linkedBrowserStatusUsesTheBrowserEndpoint() async throws {
        let server = StubServer { _ in
            .json(200, #"{"browsers":[{"browser":"Vivaldi","version":"0.1.0","all_sites":true,"seen":1800000000,"outdated":true},{"browser":"Chrome","version":"0.4.0","all_sites":true,"seen":1800000001,"outdated":false,"can_act":true}]}"#)
        }
        let browsers = try await server.client.linkedBrowsers()
        #expect(browsers == [
            .init(browser: "Vivaldi", version: "0.1.0", allSites: true, seen: 1_800_000_000, outdated: true, canAct: nil),
            .init(browser: "Chrome", version: "0.4.0", allSites: true, seen: 1_800_000_001, outdated: false, canAct: true),
        ])
        #expect(server.requests.map(\.method) == ["GET"])
        #expect(server.requests.map(\.path) == ["/app/v1/browser"])
    }

    @Test func shortcutsDecodeFromAccessAndAreOptionalForOlderServers() throws {
        let data = try DecodingTests.fixture("access")
        let decoder = SHAFTJSON.decoder()
        let current = try decoder.decode(AccessResponse.self, from: data)
        #expect(current.shortcuts?.map(\.name) == ["Make reminder"])
        #expect(current.shortcuts?.first?.present == true)
        #expect(current.shortcutsAvailable?.map(\.name) == ["Make reminder", "Lights"])
        #expect(current.shortcutsProblem == nil)

        var access = try #require(JSONSerialization.jsonObject(with: data) as? [String: Any])
        for key in ["shortcuts", "shortcuts_available", "shortcuts_problem"] { access.removeValue(forKey: key) }
        let old = try decoder.decode(AccessResponse.self, from: JSONSerialization.data(withJSONObject: access))
        #expect(old.shortcuts == nil && old.shortcutsAvailable == nil)
        #expect(AccessGrant.shortcut(id: "A", action: "revoke") == AccessGrant(grant: "shortcut", action: "revoke", what: "A"))
    }

    @Test func tailnetDecodesFromAccessAndIsOptionalForOlderServers() throws {
        let data = try DecodingTests.fixture("access")
        let decoder = SHAFTJSON.decoder()
        let current = try decoder.decode(AccessResponse.self, from: data)
        let tailnet = try #require(current.tailnet)
        #expect(tailnet.hosts.map(\.host) == ["box.tail-net.ts.net", "lab.tail-net.ts.net"])
        #expect(tailnet.hosts.map(\.port) == [443, 8443])
        #expect(tailnet.hosts.map(\.keys) == [["box-ro"], []])
        #expect(tailnet.notLive.isEmpty)
        #expect(tailnet.problem == nil)
        #expect(tailnet.editable)

        var access = try #require(JSONSerialization.jsonObject(with: data) as? [String: Any])
        access.removeValue(forKey: "tailnet")
        let old = try decoder.decode(AccessResponse.self, from: JSONSerialization.data(withJSONObject: access))
        #expect(old.tailnet == nil)
    }

    @Test func supervisorSettingsDecodeFromTheWire() throws {
        let data = Data(#"""
        {"settings":[{"name":"SHAFT_JUDGE_MODELS","value":"example","source":"default","default":"example",
        "help":"Models that judge runs.","group":"Judging","services":["api","runs"],"web":true,
        "in_file":null,"not_live":["api"],"env":null,"kind":"models","choices":["example"]}],"file":"settings.env"}
        """#.utf8)
        let response = try SHAFTJSON.decoder().decode(SupervisorSettingsResponse.self, from: data)
        #expect(response.file == "settings.env")
        #expect(response.settings == [SupervisorSetting(
            name: "SHAFT_JUDGE_MODELS", value: "example", source: "default", default: "example",
            help: "Models that judge runs.", group: "Judging", services: ["api", "runs"], web: true,
            inFile: nil, notLive: ["api"], env: nil, kind: "models", choices: ["example"])])
    }

    @Test func supervisorSettingWriteSendsNullForBothMissingValues() async throws {
        let server = StubServer { _ in .json(200, #"{"said":"saved","settings":[],"file":"settings.env"}"#) }
        let saved = try await server.client.setSupervisorSetting(key: "SHAFT_JUDGE_MODELS", value: nil, saw: nil)
        #expect(saved.said == "saved")
        let request = try #require(server.requests.first)
        #expect(request.method == "POST")
        #expect(request.path == "/app/v1/supervisor/settings")
        let body = try #require(request.json)
        #expect(Set(body.keys) == ["key", "value", "saw"])
        #expect(body["key"] as? String == "SHAFT_JUDGE_MODELS")
        #expect(body["value"] is NSNull)
        #expect(body["saw"] is NSNull)
    }

    @Test func cycleFieldsKeepTheirWireMeaning() throws {
        let planData = try DecodingTests.fixture("plan")
        var object = try #require(JSONSerialization.jsonObject(with: planData) as? [String: Any])
        object["now"] = ["state": "idle", "since": "12:05", "goal": NSNull()] as [String: Any]
        let plan = try SHAFTJSON.decoder().decode(
            CyclePlan.self, from: JSONSerialization.data(withJSONObject: object))
        #expect(plan.now.since == "12:05")
        #expect(plan.queue.rows[0].dueAt == SHAFTJSON.parseStamp("2099-11-04T12:00:00+01:00"))
        #expect(plan.queue.rows[0].dueAtIsDate == false)
        #expect(plan.queue.rows[1].dueAt == SHAFTJSON.parseStamp("2099-11-05T00:00:00Z"))
        #expect(plan.queue.rows[1].dueAtIsDate)
        #expect(plan.queue.rows[2].dueAt == nil)
        #expect(plan.queue.rows[2].dueAtIsDate == false)
        #expect(plan.queue.rows[2].dueAtText == "when ready")
        let page = try SHAFTJSON.decoder().decode(CycleDaysResponse.self, from: DecodingTests.fixture("cycles"))
        #expect(page.days[0].date == "2026-11-03")
        #expect(page.days[0].rows[2].id == "2026-11-03T13:58:40")
        #expect(page.days[0].rows[2].at == SHAFTJSON.parseStamp("2026-11-03T13:58:40+01:00"))
        #expect(page.days[0].rows[2].claim == "yes")
        #expect(page.days[0].rows[2].verdict == "partial")
        let detail = try SHAFTJSON.decoder().decode(CycleDetail.self, from: DecodingTests.fixture("cycle"))
        #expect(detail.did.usd == nil)
        #expect(detail.result?.claim == "yes")
        #expect(detail.result?.judge?.verdict == "partial")
        #expect(detail.result?.judge?.firstError == "The totals were not checked before sending.")
        #expect(detail.result?.doubts == ["step: 1; what: Check again"])
    }

    /// The Cycles panel showed no projects: the plan now carries them, open first, then closed.
    @Test func planProjectsDecodeOpenThenClosed() throws {
        let plan = try SHAFTJSON.decoder().decode(CyclePlan.self, from: DecodingTests.fixture("plan"))
        let projects = try #require(plan.projects)
        #expect(projects.open == 1)
        #expect(projects.error == "")
        #expect(projects.rows.map(\.name) == ["Monthly report", "Reconcile March"])
        let open = projects.rows[0]
        #expect(open.isOpen)
        #expect(open.health == "on track")
        #expect(open.hoursLeft == 18)
        #expect(open.budgetCalls == 40)
        #expect(open.deadline == SHAFTJSON.parseStamp("2026-11-04T09:00:00+01:00"))
        let closed = projects.rows[1]
        #expect(!closed.isOpen)
        #expect(closed.status == "done")
        #expect(closed.evidence == "Balances matched on 2 November")
        #expect(closed.closedAt == SHAFTJSON.parseStamp("2026-11-02T17:00:00+01:00"))
        #expect(closed.health == nil)
    }

    @Test func aServerWithoutProjectsStillDecodesThePlan() throws {
        var object = try #require(JSONSerialization.jsonObject(with: DecodingTests.fixture("plan")) as? [String: Any])
        object.removeValue(forKey: "projects")
        let plan = try SHAFTJSON.decoder().decode(
            CyclePlan.self, from: JSONSerialization.data(withJSONObject: object))
        #expect(plan.projects == nil)
    }

    @Test func unreadableImprovementIsNotDecodedAsNoPlan() throws {
        var object = try #require(JSONSerialization.jsonObject(with: DecodingTests.fixture("plan")) as? [String: Any])
        object["improvement"] = NSNull()
        object["improvement_error"] = "could not read memory/journal.md: denied"
        let plan = try SHAFTJSON.decoder().decode(
            CyclePlan.self, from: JSONSerialization.data(withJSONObject: object))
        #expect(plan.improvement == nil)
        #expect(plan.improvementError == "could not read memory/journal.md: denied")
    }

    @Test func aDayWithOnlySkippedLinesStillDecodesForDisplay() throws {
        var object = try #require(JSONSerialization.jsonObject(with: DecodingTests.fixture("cycles")) as? [String: Any])
        var days = try #require(object["days"] as? [[String: Any]])
        days[0]["rows"] = []
        days[0]["skipped_lines"] = 2
        object["days"] = days
        let page = try SHAFTJSON.decoder().decode(
            CycleDaysResponse.self, from: JSONSerialization.data(withJSONObject: object))
        #expect(page.days.count == 1)
        #expect(page.days[0].rows.isEmpty)
        #expect(page.days[0].skippedLines == 2)
    }

    @Test(arguments: ["2099-11-05", "2099-11-05T00:00:00Z"])
    func queueDueDatesKeepTheirWireFormat(_ due: String) throws {
        let object: [String: Any] = ["id": 1, "task": "Check", "due_at": due, "overdue": false]
        let row = try SHAFTJSON.decoder().decode(
            CyclePlan.Queue.Row.self, from: JSONSerialization.data(withJSONObject: object))
        #expect(row.dueAt == SHAFTJSON.parseStamp("2099-11-05T00:00:00Z"))
        #expect(row.dueAtIsDate == (due == "2099-11-05"))
    }

    @Test func contactsFixturesCarryPerson() throws {
        let list = try #require(JSONSerialization.jsonObject(with: DecodingTests.fixture("contacts")) as? [String: Any])
        let conversation = try #require(
            JSONSerialization.jsonObject(with: DecodingTests.fixture("contacts-messages")) as? [String: Any])
        let rows = try #require(list["contacts"] as? [[String: Any]])
        let contact = try #require(conversation["contact"] as? [String: Any])
        try #require(!rows.isEmpty)
        for row in rows + [contact] {
            let person = try #require(row["person"] as? String)
            #expect(!person.isEmpty)
        }
    }

    /// Issue #486: `Rating.about` decodes from current and older servers, and `FeedbackRequest.about` omits nil.
    @Test func ratingsDecodeAboutAndFeedbackRequestsOmitNilAbout() throws {
        let decoder = SHAFTJSON.decoder()
        let encoder = SHAFTJSON.encoder()

        let old = try decoder.decode(Rating.self, from: Data(
            #"{"id":"r1","thumb":"down","reason":"Wrong date","pending":false}"#.utf8))
        #expect(old.about == nil)
        #expect(!old.isAboutDelivery)
        let oldEncoded = try #require(JSONSerialization.jsonObject(with: encoder.encode(old)) as? [String: Any])
        #expect(oldEncoded["about"] == nil)

        let delivery = try decoder.decode(Rating.self, from: Data(
            #"{"id":"r2","thumb":"down","reason":"Notification not needed","pending":false,"about":"delivery","sent":{"ts":"2026-11-03T14:06:00+01:00","via":"inbox"}}"#.utf8))
        #expect(delivery.about == "delivery")
        #expect(delivery.isAboutDelivery)
        let deliveryData = try encoder.encode(delivery)
        let deliveryEncoded = try #require(JSONSerialization.jsonObject(with: deliveryData) as? [String: Any])
        #expect(deliveryEncoded["about"] as? String == "delivery")
        #expect(try decoder.decode(Rating.self, from: deliveryData) == delivery)

        let plainChat = try #require(JSONSerialization.jsonObject(
            with: encoder.encode(FeedbackRequest.rateChat(cid: "c1", k: 2, thumb: "down", reason: "wrong"))) as? [String: Any])
        #expect(plainChat["about"] == nil)

        let deliveryChat = try #require(JSONSerialization.jsonObject(
            with: encoder.encode(FeedbackRequest.rateChat(
                cid: "c1", k: 2, thumb: "down", reason: "Notification not needed", about: "delivery"))) as? [String: Any])
        #expect(deliveryChat["about"] as? String == "delivery")
        #expect(deliveryChat["reason"] as? String == "Notification not needed")

        let plainMessage = try #require(JSONSerialization.jsonObject(
            with: encoder.encode(FeedbackRequest.rateMessage(file: "m.md", thumb: "down"))) as? [String: Any])
        #expect(plainMessage["about"] == nil)

        let deliveryMessage = try #require(JSONSerialization.jsonObject(
            with: encoder.encode(FeedbackRequest.rateMessage(
                file: "m.md", thumb: "down", reason: "Notification not needed", about: "delivery"))) as? [String: Any])
        #expect(deliveryMessage["about"] as? String == "delivery")

        let cycle = try #require(JSONSerialization.jsonObject(
            with: encoder.encode(FeedbackRequest.rateCycle(ts: "2026-11-03T13:58:40", thumb: "down", reason: "wrong"))) as? [String: Any])
        #expect(cycle["about"] == nil)
    }

    @Test(arguments: fixtureFiles())
    func fixtureDecodes(_ url: URL) throws {
        let data = try Data(contentsOf: url)
        let json = try JSONSerialization.jsonObject(with: data, options: [.fragmentsAllowed])
        let checked = try FixtureShape.check(json, name: url.lastPathComponent)
        #expect(checked > 0, "\(url.lastPathComponent): nothing in it was an /app/v1 answer")
    }
}

/// Decodes a fixture by its shape and checks the model kept every non-null field.
enum FixtureShape {
    struct Unmatched: Error, CustomStringConvertible {
        let description: String
    }

    /// Check `json` (an answer, or a list or map of answers) and return how many answers it held.
    static func check(_ json: Any, name: String) throws -> Int {
        if let list = json as? [Any] {
            return try list.enumerated().reduce(0) { $0 + (try check($1.element, name: "\(name)[\($1.offset)]")) }
        }
        guard let object = json as? [String: Any] else {
            throw Unmatched(description: "\(name): not a JSON object or list")
        }
        if let decode = decoder(for: Set(object.keys)) {
            try decode(object, name)
            return 1
        }
        // A map of named answers, including error fixtures wrapped in {status, body}.
        if !object.isEmpty, object.values.allSatisfy({ $0 is [String: Any] || $0 is [Any] }) {
            return try object.keys.sorted().reduce(0) { $0 + (try check(object[$1]!, name: "\(name).\($1)")) }
        }
        throw Unmatched(description: "\(name): matches no /app/v1 model (keys: \(object.keys.sorted()))")
    }

    typealias Decode = ([String: Any], String) throws -> Void

    static func decoder(for keys: Set<String>) -> Decode? {
        func has(_ wanted: String...) -> Bool { wanted.allSatisfy(keys.contains) }
        if has("instance", "partial", "version", "live") { return roundTrip(Feed.self) }
        if has("seq", "type", "reply") { return roundTrip(ChatStreamEvent.self) }
        if has("instances", "badge") { return roundTrip(InstancesResponse.self) }
        if has("contact", "messages", "more", "limits") { return roundTrip(ContactMessagesResponse.self) }
        if has("contacts", "ready", "stopped") { return roundTrip(ContactsResponse.self) }
        if keys == ["approvals", "pending"] { return roundTrip(ApprovalsResponse.self) }
        if keys == ["approval"] { return roundTrip(ApprovalResponse.self) }
        if keys == ["pins"] || keys == ["pins", "sidebar_pins"] { return roundTrip(PinsResponse.self) }
        if keys == ["releases"] { return roundTrip(ChangelogResponse.self) }
        if has("pid", "state", "stale") { return roundTrip(ServerRestart.self) }
        if has("threads", "from") { return roundTrip(ThreadsResponse.self) }
        if has("now", "check", "queue") { return roundTrip(CyclePlan.self) }
        if has("days", "next", "judge_error") { return roundTrip(CycleDaysResponse.self) }
        if has("id", "at", "did") { return roundTrip(CycleDetail.self) }
        if has("works", "upkeep", "unfiled") { return roundTrip(InstanceWork.self) }
        if has("id", "events", "results", "promises", "chats") { return roundTrip(WorkDetail.self) }
        if has("items", "count", "by_instance") { return roundTrip(WaitingResponse.self) }
        if has("chats") { return roundTrip(ChatsResponse.self) }
        if has("own", "backends", "choices") { return roundTrip(ChatModelMenu.self) }
        if has("dir", "max_bytes", "docs") { return roundTrip(DocsList.self) }
        if has("dir", "artifacts") { return roundTrip(ArtifactsList.self) }
        if has("slug", "version", "html", "problems") { return roundTrip(ArtifactPage.self) }
        if has("path", "text", "sha", "threads") { return roundTrip(DocumentDetail.self) }
        if keys == ["versions"] { return roundTrip(DocumentVersions.self) }
        if has("path", "id", "first", "changes") { return roundTrip(DocumentVersionDetail.self) }
        if has("events", "badge") { return roundTrip(PushLatest.self) }
        if has("instance", "done", "paused") { return roundTrip(SetupInstanceResponse.self) }
        if keys == ["instance", "then"] { return roundTrip(SetupAutonomyResponse.self) }
        if keys == ["drives"] { return roundTrip(DrivePresets.self) }
        if keys == ["value", "choices", "backend", "backends"] { return roundTrip(InstanceSettings.Model.self) }
        if keys == ["deleted", "archive"] { return roundTrip(DeleteInstanceResponse.self) }
        if keys == ["names"] { return roundTrip(SetupSecretNames.self) }
        if keys == ["keys"] || keys == ["keys", "warning"] { return roundTrip(InstanceKeys.self) }
        if keys == ["hosts"] || keys == ["hosts", "added"] { return roundTrip(SSHHosts.self) }
        if keys == ["host", "port", "host_key", "key_type", "fingerprint"] { return roundTrip(SSHScan.self) }
        if keys == ["runs"] { return roundTrip(SSHRunLog.self) }
        if has("provider", "covers", "off") { return roundTrip(ProviderUseResponse.self) }
        if has("provider", "ok", "models") { return roundTrip(ProviderCheckResponse.self) }
        if has("instance", "browser", "google_accounts") { return roundTrip(AccessResponse.self) }
        if has("instance", "token", "paired", "service", "pairing") { return roundTrip(TelegramStatus.self) }
        if has("alias", "labels") { return roundTrip(GoogleLabels.self) }
        if has("alias", "calendars") { return roundTrip(GoogleCalendars.self) }
        if keys == ["server", "api"] { return roundTrip(ServerVersion.self) }
        if has("status", "body") {
            return { object, name in
                let status = try #require(object["status"] as? Int, "\(name): missing integer status")
                let body = try #require(object["body"] as? [String: Any], "\(name): missing error body")
                try roundTrip(ErrorBody.self)(body, "\(name).body")
                let data = try JSONSerialization.data(withJSONObject: body)
                let decoded = try SHAFTJSON.decoder().decode(ErrorBody.self, from: data)
                // docs/app-api.md §1.5: the status belonging to each error code.
                let statuses = [
                    "bad_request": 400, "unpaired": 401,
                    "login": 403, "host": 403, "pair_expired": 403,
                    "not_found": 404, "method": 405,
                    "refused": 409, "not_replying": 409, "stale": 409, "too_big": 409, "stale_version": 409,
                    "changed": 409, "secret": 409, "exists": 409,
                    "too_large": 413, "internal": 500, "mailbox": 502, "push_off": 503,
                ]
                let expected = try #require(statuses[decoded.error.code], "\(name): undocumented error code")
                let error = APIError.server(status: status, error: decoded.error)
                #expect(error.status == expected, "\(name): wrong status for \(decoded.error.code)")
            }
        }
        if has("error") { return roundTrip(ErrorBody.self) }
        if has("device", "secret") { return roundTrip(PairResponse.self) }
        if keys == ["id", "key"] { return roundTrip(MailboxKey.self) }
        if has("orders", "dropped", "max_orders") { return roundTrip(StandingOrders.self) }
        if has("alerts", "ended", "devices") { return roundTrip(UrgentAlerts.self) }
        if has("push") { return roundTrip(PushRegisterResponse.self) }
        if has("on", "reason", "problem") { return roundTrip(PushStatus.self) }
        if has("unread", "badge") { return roundTrip(SeenResponse.self) }
        if has("said", "thread") { return roundTrip(CommentResponse.self) }
        if has("said", "path", "sha") { return roundTrip(DocSaveResponse.self) }
        if has("said", "chat", "file") { return roundTrip(SendResponse.self) }
        if has("said", "id") { return roundTrip(FeedbackResponse.self) }
        if keys == ["chat", "said"] { return roundTrip(NewThreadResponse.self) }
        if keys == ["said"] { return roundTrip(SaidResponse.self) }
        if keys == ["removed"] { return roundTrip(RemovedResponse.self) }
        if keys == ["ok"] { return roundTrip(OkResponse.self) }
        if keys == ["seen"] { return roundTrip(PageSeenResponse.self) }
        return nil
    }

    /// Decode as `T`, encode it back, and require every non-null key of the fixture in the result: a field the
    /// server sends that the model drops fails here.
    static func roundTrip<T: Codable>(_ type: T.Type) -> Decode {
        { object, name in
            let data = try JSONSerialization.data(withJSONObject: object)
            let value: T
            do {
                value = try SHAFTJSON.decoder().decode(T.self, from: data)
            } catch {
                throw Unmatched(description: "\(name) as \(T.self): \(error)")
            }
            if let feed = value as? Feed {
                for item in feed.content?.items ?? [] {
                    if case .unknown(let key, let type) = item {
                        throw Unmatched(description: "\(name): item \(key) has a type the Kit does not know: \(type)")
                    }
                }
            }
            let back = try JSONSerialization.jsonObject(with: SHAFTJSON.encoder().encode(value))
            try requireKeys(object, in: back, at: "\(name) (\(T.self))")
        }
    }

    static func requireKeys(_ fixture: Any, in decoded: Any, at path: String) throws {
        if let fixture = fixture as? [String: Any] {
            guard let decoded = decoded as? [String: Any] else {
                throw Unmatched(description: "\(path): the model has no object here")
            }
            for (key, value) in fixture where !(value is NSNull) {
                guard let kept = decoded[key] else {
                    throw Unmatched(description: "\(path).\(key): the fixture has it, the model drops it")
                }
                try requireKeys(value, in: kept, at: "\(path).\(key)")
            }
        } else if let fixture = fixture as? [Any] {
            guard let decoded = decoded as? [Any], decoded.count == fixture.count else {
                throw Unmatched(description: "\(path): the model's list differs in length")
            }
            for (index, element) in fixture.enumerated() {
                try requireKeys(element, in: decoded[index], at: "\(path)[\(index)]")
            }
        }
    }
}

struct DecodingTests {
    static func fixture(_ name: String) throws -> Data {
        let url = FixtureTests.fixtureDirectory.appending(path: "\(name).json")
        return try Data(contentsOf: url)
    }

    /// A feed fixture's `version` and `live`, read from the fixture: the server regenerates them whenever the feed's
    /// shape changes, so a test compares against the fixture rather than a copy of its hash.
    static func revision(_ name: String) throws -> (version: String, live: String) {
        let feed = try SHAFTJSON.decoder().decode(Feed.self, from: fixture(name))
        return (feed.version, feed.live)
    }

    @Test func timestampsKeepTheirOffset() throws {
        // 14:02:11 at +01:00 is 13:02:11 UTC; a July stamp at +02:00 is two hours ahead of UTC (§1.6).
        let winter = try #require(SHAFTJSON.parseStamp("2026-11-03T14:02:11+01:00"))
        #expect(winter == Date(timeIntervalSince1970: 1_793_710_931))
        let summer = try #require(SHAFTJSON.parseStamp("2026-07-03T14:02:11+02:00"))
        #expect(summer == Date(timeIntervalSince1970: 1_783_080_131))
    }

    @Test func aTimestampWithoutOffsetIsRefused() {
        // A stored local time that reached the wire unstamped must not be read in the device's zone.
        #expect(SHAFTJSON.parseStamp("2026-11-03T14:02:11") == nil)
        let row = #"{"chats": [{"id": "web-1", "created": "2026-11-03T14:02:11", "ended": "2026-11-03T14:02:11+01:00", "excerpt": "", "messages": 0}]}"#
        #expect(throws: DecodingError.self) {
            try SHAFTJSON.decoder().decode(ChatsResponse.self, from: Data(row.utf8))
        }
    }

    @Test func theFailedFeedReadsAsTheServerSendsIt() throws {
        let feed = try SHAFTJSON.decoder().decode(Feed.self, from: Self.fixture("failed"))
        let content = try #require(feed.content)
        #expect(feed.partial == false)
        #expect(content.items.map(\.key) == ["u0", "a1", "s20261103-140230-118204-from-wisp.md",
                                             "b20261103-140301-552019-from-operator.md", "u2", "a3", "u4", "a5", "u6", "a7"])
        guard case .assistant(let failed) = content.items[5] else { Issue.record("a3 is not an answer"); return }
        #expect(failed.failure?.retry?.retryOf == 3)
        #expect(failed.failure?.retry?.confirm == nil)
        guard case .user(let first) = content.items[0] else { Issue.record("u0 is not a user turn"); return }
        #expect(first.attachments.first?.url == "/app/v1/file/chat/web-3f9a1c0d7e2b4a65/0/0")
        #expect(content.chat?.ended == nil)
        #expect(content.canEnd)
    }

    @Test func assistantSpokenDecodesTolerantly() throws {
        let fields = #""key":"a1","k":1,"ts":"2026-12-14T09:00:00Z","content":"👩‍💻e\u0301 \n Rest  ","activity":[],"incomplete":false,"docs":[],"answered":[],"opened":[],"last":true"#
        let decoder = SHAFTJSON.decoder()
        let old = try decoder.decode(AssistantItem.self, from: Data("{\(fields)}".utf8))
        #expect(old.spoken == nil)
        #expect(old.unheard == nil)
        for invalid in ["null", "{}", #"{"chars":"five","line":"Interrupted aloud"}"#] {
            let answer = try decoder.decode(AssistantItem.self, from: Data(#"{\#(fields),"spoken":\#(invalid)}"#.utf8))
            #expect(answer.spoken == nil)
            #expect(answer.unheard == nil)
        }

        let cases: [(String, String?)] = [
            ("5", "Rest  "), ("4", "\u{0301} \n Rest  "), ("0", "👩‍💻e\u{0301} \n Rest  "),
            ("null", nil), ("-1", nil), ("12", nil), ("14", nil), ("100", nil),
        ]
        for (chars, rest) in cases {
            let spoken = #"{"chars":\#(chars),"exact":false,"why":"speech","line":"Interrupted aloud"}"#
            let answer = try decoder.decode(AssistantItem.self, from: Data(#"{\#(fields),"spoken":\#(spoken)}"#.utf8))
            #expect(answer.spoken?.chars == Int(chars))
            #expect(answer.spoken?.line == "Interrupted aloud")
            #expect(answer.unheard == rest)
            #expect(try decoder.decode(AssistantItem.self, from: SHAFTJSON.encoder().encode(answer)) == answer)
        }
    }

    @Test func aPartialFeedKeepsWhatItLeavesOut() throws {
        let full = try SHAFTJSON.decoder().decode(Feed.self, from: Self.fixture("queued"))
        let partial = try SHAFTJSON.decoder().decode(Feed.self, from: Self.fixture("live-partial"))
        #expect(partial.partial)
        #expect(partial.content == nil)
        let merged = full.merging(partial)
        #expect(merged.version == partial.version)
        #expect(merged.live == partial.live)
        #expect(merged.version != full.version)
        #expect(merged.reply?.answer == "October's report is running; so far 214 accounts reconciled.")
        // The working lines (§4.6) come with the running reply and move with `live`
        #expect(merged.reply?.said == ["I'll look at the ledger, then run October's report."])
        #expect(merged.content == full.content)
        #expect(merged.content?.queued.first?.mid == "9d3e0f2a-6b1c-4a7d-8e5f-3c2b1a0d9e8f")
    }

    @Test func anUnknownItemTypeDoesNotBreakTheFeed() throws {
        let json = #"{"key": "x1", "type": "poll", "ts": "2026-11-03T14:02:11+01:00"}"#
        let item = try SHAFTJSON.decoder().decode(FeedItem.self, from: Data(json.utf8))
        #expect(item == .unknown(key: "x1", type: "poll"))
    }
}

@Suite struct ChangelogDecodingTests {
    @Test func theServersReleaseNotesDecodeNewestFirst() throws {
        let answer = try SHAFTJSON.decoder().decode(ChangelogResponse.self, from: DecodingTests.fixture("changelog"))
        #expect(answer.releases.map(\.tag) == ["v0.2.0", "v0.1.0"])
        #expect(answer.releases.map(\.running) == [true, false])
        #expect(answer.releases.map(\.title) == ["pop out artifacts", ""])
        #expect(answer.releases[0].body.contains("**reopens**"))
        #expect(answer.releases[0].shownDate != "2026-12-02")   // a day the device writes, not the raw text
        #expect(ChangelogRelease(tag: "x", date: "soon", body: "", running: false).shownDate == "soon")
    }
}
