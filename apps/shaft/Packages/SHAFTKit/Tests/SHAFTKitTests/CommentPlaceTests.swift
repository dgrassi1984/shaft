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

    /// Bug found in review: the server's text has a sign before a picture's words, the app's has not, so the text around
    /// the right passage did not fit and that around another could.
    @Test func aPictureBesideAPassageIsTheSameInBothTexts() throws {
        var item = try thread()
        let tail = String(repeating: "r", count: 31)
        for (source, exact, prefix, suffix, words) in [
            ("left ![cat](url) red fox \(tail)\n\nother left dog red fox \(tail)", "red fox", "\nleft 🖼 cat ", " " + tail, "red fox"),
            ("left ![ ](url) red fox\n\nother left dog red fox", "red fox", "\nleft 🖼 image ", "", "red fox"),
            ("left ![](url) red fox\n\nother left dog red fox", "red fox", "\nleft 🖼 image ", "", "red fox"),
            ("left ![images of](url), red fox\n\nother red fox", "red fox", "\nleft 🖼 images of, ", "", "red fox"),
            ("left ![cat](url) red fox\n\ncat red fox", "left 🖼 cat red", "\n", " fox", "left cat red"),
            ("red fox ![cat](url)\n\nred fox dog", "red fox", "\n", " 🖼 cat", "red fox"),
        ] {
            let rendered = RenderedText.plain(source)
            item.place = .found(CommentPlace(how: "same", exact: exact, prefix: prefix, suffix: suffix, start: 90))
            let found = try #require(Anchoring.locate(item, in: rendered), "\(source)")
            #expect((rendered as NSString).substring(with: found.range) == words)
            #expect(found.range.location == (rendered as NSString).range(of: words).location, "\(source)")
        }
        // A picture without words is no text to mark, and a word is not taken for one
        for (exact, source) in [("🖼 image", "X"), ("🖼 images", "s"), ("🖼 image", "![](url) X")] {
            item.place = .found(CommentPlace(how: "same", exact: exact, prefix: "", suffix: "", start: 0))
            let found = Anchoring.locate(item, in: RenderedText.plain(source))
            #expect(found == nil || found?.range.length == 1 && source.hasPrefix("!"), "\(source)")
        }
        item.place = .found(CommentPlace(how: "same", exact: "red", prefix: "\nleft🖼 cat ", suffix: "", start: 0))
        #expect(try #require(Anchoring.locate(item, in: RenderedText.plain("left![cat](url) red\n\nother red"))).loose == false)
        // Drawn as in the server's text somewhere else, both fit: the page says approximate
        item.place = .found(CommentPlace(how: "same", exact: "red fox", prefix: "\nleft 🖼 cat ", suffix: " " + tail, start: 12))
        let two = RenderedText.plain("left ![cat](url) red fox \(tail)\n\nother left 🖼 cat red  fox \(tail)")
        #expect(try #require(Anchoring.locate(item, in: two)).loose)
    }

    @Test func equalPassagesUseContextThenStart() throws {
        var item = try thread()
        let text = "First copy. Second copy."
        let second = (text as NSString).range(of: "copy", options: .backwards)
        item.place = .found(CommentPlace(how: "same", exact: "copy", prefix: "Second ", suffix: ".", start: 0))
        #expect(Anchoring.locate(item, in: text)?.range == second)
        item.place = .found(CommentPlace(how: "same", exact: "copy", prefix: "Old text ", suffix: "!", start: second.location))
        let found = try #require(Anchoring.locate(item, in: text))
        #expect(found.range == second)
        #expect(found.loose)
    }

    @Test func equallyContextualPassagesUseStart() throws {
        var item = try thread()
        for (text, exact, shown) in [
            ("A copy. A copy.", "copy", "copy"),
            ("A co  py. A co  py.", "co py", "co  py"),
        ] {
            let second = (text as NSString).range(of: shown, options: .backwards)
            for (prefix, suffix) in [("A ", "."), ("", "")] {
                item.place = .found(CommentPlace(how: "same", exact: exact, prefix: prefix,
                                                 suffix: suffix, start: second.location))
                #expect(Anchoring.locate(item, in: text)?.range == second)
            }
        }
    }

    @Test func findsOverlapsAndIgnoresBlankExact() throws {
        let anchor = CommentAnchor(exact: "aaa", prefix: "", suffix: "", start: 1)
        #expect(Anchoring.locate(anchor, in: "aaaa") == NSRange(location: 1, length: 3))

        var item = try thread()
        item.place = .found(CommentPlace(how: "same", exact: "a a", prefix: "", suffix: "", start: 3))
        #expect(Anchoring.locate(item, in: "a  a  a")?.range == NSRange(location: 3, length: 4))
        for exact in ["", " \n"] {
            item.place = .found(CommentPlace(how: "removed", exact: exact, prefix: "", suffix: "", start: 0))
            #expect(Anchoring.locate(item, in: "Original text \n") == nil)
        }
    }

    @Test func placeUsesWhitespaceInTheQuoteAndItsContext() throws {
        var item = try thread()
        let text = "First item\n  (draft)\tstop. Next\tline\nitem\t(draft)\n end."
        item.place = .found(CommentPlace(how: "rewritten", exact: "item (draft)", prefix: "  Next line ",
                                         suffix: " end.  ", start: 0))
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
    @Test func longestLineTriesWhitespaceAfterLiteral() throws {
        var item = try thread()
        let shown = "First item second item"
        item.place = .found(CommentPlace(how: "removed", exact: "Old header\nFirst item  second item",
                                         prefix: "", suffix: "", start: 0))
        #expect(Anchoring.locate(item, in: shown)?.range == NSRange(location: 0, length: shown.utf16.count))
    }
}
