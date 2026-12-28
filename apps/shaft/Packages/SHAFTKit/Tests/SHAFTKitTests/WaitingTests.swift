import Foundation
import Testing
@testable import SHAFTKit

struct WaitingTests {
    private static let list = #"""
    {"items":[
     {"kind":"approval","id":"0123456789abcdef","instance":"my_agent","title":"Move event: Planning call",
      "detail":"2026-12-12 16:00–17:00","at":"2026-12-10T16:00:00+01:00","until":"2026-12-11T16:00:00+01:00",
      "cid":null,"key":null},
     {"kind":"question","id":"s2026-12-10T16%3A00.json","instance":"my_agent","title":"Which plan?","detail":null,
      "at":"2026-12-10T16:05:00+01:00","until":null,"cid":"web-abc123","key":"s2026-12-10T16%3A00.json"},
     {"kind":"question","id":"s2","instance":"my_agent","title":"Main one?","detail":null,"at":null,"until":null,
      "cid":"from","key":"s2"},
     {"kind":"reminder","id":"r-20261210-0123abcd","instance":null,"title":"Call back","detail":null,
      "at":"2026-12-10T09:00:00+01:00","until":null,"cid":null,"key":null},
     {"kind":"something_new","id":"x","instance":"my_agent","title":"Later kind","detail":null,"at":null,"until":null,
      "cid":null,"key":null}
    ],"count":4,"by_instance":{"my_agent":4}}
    """#

    @Test func theListDecodesEveryKindAndKeepsAnUnknownOne() throws {
        let answer = try SHAFTJSON.decoder().decode(WaitingResponse.self, from: Data(Self.list.utf8))
        #expect(answer.count == 4)
        #expect(answer.byInstance == ["my_agent": 4])
        #expect(answer.items.map(\.knownKind) == [.approval, .question, .question, .reminder, nil])
        #expect(answer.items.map(\.instanceWaits) == [true, true, true, false, true])
        let approval = answer.items[0]
        #expect(approval.itemID == "0123456789abcdef")
        #expect(approval.until == SHAFTJSON.parseStamp("2026-12-11T16:00:00+01:00"))
        #expect(approval.chat == nil)
        // ids are unique across kinds even when two kinds share an item id
        #expect(Set(answer.items.map(\.id)).count == answer.items.count)
    }

    @Test func aQuestionOpensItsThreadOrMainAndNothingElseOpensAChat() throws {
        let answer = try SHAFTJSON.decoder().decode(WaitingResponse.self, from: Data(Self.list.utf8))
        #expect(answer.items[1].chat == ChatTarget(instance: "my_agent", cid: "web-abc123"))
        #expect(answer.items[1].chat?.ref == .thread("web-abc123"))
        #expect(answer.items[2].chat?.ref == .from)
        #expect(answer.items[3].chat == nil)   // a reminder opens Reminders, not a chat
    }

    @Test func meetingsDecodeVoicesLeniently() throws {
        let decoder = SHAFTJSON.decoder()
        let rows = try decoder.decode([WaitingItem].self, from: Data(#"""
        [{"kind":"meeting","id":"m-example","title":"Planning","instance":null,"voices":3},
         {"kind":"meeting","id":"m-file","title":"Planning","voices":0},
         {"kind":"question","id":"q","title":"Question"},
         {"kind":"meeting","id":"m-old","title":"Planning","voices":"invalid"}]
        """#.utf8))
        #expect(rows[0].knownKind == .meeting)
        #expect(rows[0].id == "meeting:m-example")
        #expect(rows[0].instance == nil && rows[0].chat == nil)
        #expect(rows.map(\.voices) == [3, 0, nil, nil])
        #expect(rows.map(\.instanceWaits) == [false, false, true, false])
    }

    @Test func loginAndSSHDecodeAsInstanceWaitsInWork() throws {
        let response = try SHAFTJSON.decoder().decode(WaitingResponse.self, from: Data(#"""
        {"items":[
          {"kind":"login","id":"example:reports","instance":"example","title":"reports"},
          {"kind":"ssh","id":"example:h-1234abcd","instance":"example","title":"Example host"}
        ]}
        """#.utf8))
        #expect(response.items.map(\.knownKind) == [.login, .ssh])
        #expect(response.items.allSatisfy { $0.instanceWaits })
        #expect(response.count == 2)
        let sections = WorkPage.sections(works: [], waiting: response.items, live: [], routines: [],
            fallbackPromises: [], upkeep: [], upkeepCount: 0, instance: "example", query: "")
        #expect(sections.waiting == response.items.map { .item($0, work: nil) })
        #expect(sections.meetings.isEmpty)
    }

    @Test func instanceCountsAreOptional() throws {
        let response = #"{"instances":[],"badge":0,"waiting":{"count":2,"by_instance":{"my_agent":2}}}"#
        let counts = try #require(SHAFTJSON.decoder().decode(InstancesResponse.self, from: Data(response.utf8)).waiting)
        #expect(counts == WaitingCounts(count: 2, byInstance: ["my_agent": 2]))
        let old = try SHAFTJSON.decoder().decode(InstancesResponse.self, from: Data(#"{"instances":[],"badge":0}"#.utf8))
        #expect(old.waiting == nil)
    }

    @Test func ignoreSendsKeysOrAnAgeAndNothingElse() throws {
        let encoder = SHAFTJSON.encoder()
        #expect(String(decoding: try encoder.encode(WaitingIgnoreRequest.questions(["s2"])), as: UTF8.self)
                == #"{"questions":["s2"]}"#)
        #expect(String(decoding: try encoder.encode(WaitingIgnoreRequest.olderThan(days: 7)), as: UTF8.self)
                == #"{"older_than_days":7}"#)
        let answer = try SHAFTJSON.decoder().decode(WaitingIgnoreResponse.self,
                                                    from: Data(#"{"ignored":2,"skipped":["sx"]}"#.utf8))
        #expect(answer == WaitingIgnoreResponse(ignored: 2, skipped: ["sx"]))
    }

    @Test func theTitleSaysHowManyThingsWait() {
        #expect(ConversationLabels.waiting(1) == "1 waiting for you")
        #expect(ConversationLabels.waiting(3) == "3 waiting for you")
    }
}
