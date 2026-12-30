import Foundation
import Testing
@testable import SHAFTKit

struct CommentPlaceTests {
    private func thread(_ place: String? = nil) throws -> CommentThread {
        let field = place.map { ", \"place\": \($0)" } ?? ""
        let json = """
        {"id":"c1","doc":"example.md","by":"operator","state":"open","created":"2026-01-01T00:00:00Z",
         "anchor":{"exact":"Original text","prefix":"","suffix":"","start":0},
         "doc_changed":true,"posts":[],"unsectioned":[]\(field)}
        """
        return try SHAFTJSON.decoder().decode(CommentThread.self, from: Data(json.utf8))
    }

    @Test func placeDecodesAndRoundTrips() throws {
        let cases: [(String?, CommentThread.Placement)] = [
            (nil, .absent),
            ("null", .missing),
            ("false", .absent),
            (#"{"how":"same","exact":"Current words","prefix":"","suffix":"","start":0}"#,
             .found(CommentPlace(how: "same", exact: "Current words", prefix: "", suffix: "", start: 0))),
            (#"{"how":"future","exact":"Current words","prefix":"","suffix":"","start":0}"#,
             .found(CommentPlace(how: "future", exact: "Current words", prefix: "", suffix: "", start: 0))),
        ]
        for (json, expected) in cases {
            let decoded = try thread(json)
            #expect(decoded.place == expected)
            let data = try SHAFTJSON.encoder().encode(decoded)
            #expect(try SHAFTJSON.decoder().decode(CommentThread.self, from: data) == decoded)
            let object = try #require(JSONSerialization.jsonObject(with: data) as? [String: Any])
            switch expected {
            case .absent: #expect(object["place"] == nil)
            case .missing: #expect(object["place"] is NSNull)
            case .found: #expect(object["place"] is [String: Any])
            }
        }
    }

    @Test func legacyUsesAnchorButNullDoesNot() throws {
        let original = "Original text"
        let legacy = try thread()
        let missing = try thread("null")
        #expect(Anchoring.locate(legacy, in: original)?.range == NSRange(location: 0, length: original.utf16.count))
        #expect(Anchoring.locate(missing, in: original) == nil)
    }

    @Test func placeKindsDistinguishThePassageFromItsNeighbourhood() throws {
        var item = try thread()
        let current = "Current words"
        for (how, loose) in [("same", false), ("rewritten", false), ("removed", true), ("near", true), ("future", true)] {
            item.place = .found(CommentPlace(how: how, exact: current, prefix: "", suffix: "", start: 0))
            let found = try #require(Anchoring.locate(item, in: current))
            #expect(found.range == NSRange(location: 0, length: current.utf16.count))
            #expect(found.loose == loose)
            #expect(Anchoring.locate(item, in: "Original text") == nil)
        }
    }

    @Test func equalPassagesUseContextThenStart() throws {
        var item = try thread()
        let text = "First copy. Second copy."
        let second = (text as NSString).range(of: "copy", options: .backwards)
        item.place = .found(CommentPlace(how: "same", exact: "copy", prefix: "Second ", suffix: ".", start: 0))
        #expect(Anchoring.locate(item, in: text)?.range == second)
        item.place = .found(CommentPlace(how: "same", exact: "copy", prefix: "Old text ", suffix: "!", start: second.location))
        #expect(Anchoring.locate(item, in: text)?.range == second)
    }

    @Test func placeUsesWhitespaceInTheQuoteAndItsContext() throws {
        var item = try thread()
        let text = "First item\n  (draft)\tstop. Next\tline\nitem\t(draft)\n end."
        item.place = .found(CommentPlace(how: "rewritten", exact: "item (draft)", prefix: "Next line ",
                                         suffix: " end.", start: 0))
        let second = (text as NSString).range(of: "item\t(draft)")
        #expect(Anchoring.locate(item, in: text)?.range == second)
    }

    @Test func placeFallsBackToItsLongestLine() throws {
        var item = try thread()
        let nearby = "The nearby paragraph"
        item.place = .found(CommentPlace(how: "removed", exact: "Old\n" + nearby, prefix: "", suffix: "", start: 0))
        let found = try #require(Anchoring.locate(item, in: nearby))
        #expect(found.range == NSRange(location: 0, length: nearby.utf16.count))
        #expect(found.loose)
    }
}
