import Foundation
import Testing
@testable import SHAFTKit

struct TextChangesTests {
    private func applied(_ old: String, _ new: String) -> String {
        let text = NSMutableString(string: old)
        for change in TextChanges(from: old, to: new).changes.reversed() {
            text.replaceCharacters(in: change.range, with: change.text)
        }
        return text as String
    }

    /// Where the caret before `mark` in `old` goes in `new`: what follows it there.
    private func after(_ mark: String, _ old: String, _ new: String) -> String {
        let at = (old as NSString).range(of: mark).location
        return (new as NSString).substring(from: TextChanges(from: old, to: new).moved(at))
    }

    @Test(arguments: [
        ("", ""), ("", "a"), ("a", ""), ("one\ntwo\n", "one\ntwo\n"), ("one\ntwo", "one\ntwo\n"),
        ("one\ntwo\nthree\n", "zero\none\n2\nthree\nfour"), ("a\na\na\n", "a\na\n"), ("a\r\nb\r\n", "a\r\nc\r\n"),
        ("caf\u{e9}\n", "cafe\u{301}\n"), ("x \u{1F600} y", "x \u{1F601} y"), ("\u{1F600}", "\u{1F600}\u{1F600}"), ("\n\n", "\n"),
    ])
    func theChangesMakeTheNewText(old: String, new: String) {
        #expect(Array(applied(old, new).utf16) == Array(new.utf16))
        #expect(Array(applied(new, old).utf16) == Array(old.utf16))
    }

    @Test func manyRandomTexts() {
        var random = SystemRandomNumberGenerator()
        let parts = ["a", "b", "\n", "\n", "the pond", " ", "\u{1F600}", "\u{1F601}", "\u{e9}"]
        for _ in 0..<2000 {
            let old = (0..<Int.random(in: 0...12, using: &random)).map { _ in parts.randomElement()! }.joined()
            let new = (0..<Int.random(in: 0...12, using: &random)).map { _ in parts.randomElement()! }.joined()
            #expect(Array(applied(old, new).utf16) == Array(new.utf16), "\(old.debugDescription) \(new.debugDescription)")
            let changes = TextChanges(from: old, to: new)
            let moved = (0...old.utf16.count).map(changes.moved)
            #expect(moved == moved.sorted() && moved.allSatisfy { (0...new.utf16.count).contains($0) })
        }
    }

    /// The bug: a version that came sent the caret to the end, and the next words went there.
    @Test func theCaretStaysByItsWords() {
        let old = "# Garden\n\nThe gate is green.\n\nThe pond is small.\n"
        let new = "# Garden, new\n\nA line.\n\nThe gate is green.\n\nThe pond is wide.\n\nMore.\n"
        #expect(after("green", old, new).hasPrefix("green"))
        #expect(after("The gate", old, new).hasPrefix("The gate"))
        #expect(after("pond", old, new).hasPrefix("pond"))
        #expect(after(".\n\nThe pond", old, new).hasPrefix(".\n\nThe pond"))
    }

    @Test func atTheEndItStaysWhenLinesAreAdded() {
        #expect(TextChanges(from: "one\n", to: "one\ntwo\n").moved(4) == 4)
        #expect(TextChanges(from: "one", to: "one\ntwo").moved(3) == 3)
    }

    @Test func inWordsThatWereReplacedItStaysWithin() {
        let changes = TextChanges(from: "the green gate", to: "the red gate")
        #expect(changes.moved(8) == 7 && changes.moved(10) == 8)
    }

    /// A paragraph is one line: with words changed before and after the caret, it stays by its own.
    @Test func betweenTwoChangesInALineItStays() {
        #expect(after("cat", "red the cat green\n", "orange the cat blue\n") == "cat blue\n")
    }

    @Test func neverWithinACharacter() {
        #expect([1, 3].contains(TextChanges(from: "a12b", to: "a\u{1F600}b").moved(2)))
        #expect(TextChanges(from: "a12b", to: "a\r\nb").moved(2) == 1)
        #expect(TextChanges(from: "a123b", to: "a\r\n\u{301}b").moved(3) != 2)
    }

    /// Everything rewritten in a long document: compared line by line in place, not each with all the others for minutes.
    @Test func aLongRewriteDoesNotTakeLong() {
        let old = String(repeating: "a\n", count: 10_000), new = String(repeating: "b\n", count: 10_000)
        let began = ContinuousClock.now
        #expect(applied(old, new) == new)
        #expect(ContinuousClock.now - began < .seconds(5))
    }

    private func selected(_ words: String, _ old: String, _ new: String) -> String {
        let range = TextChanges(from: old, to: new).moved((old as NSString).range(of: words))
        return (new as NSString).substring(with: range)
    }

    /// The bug: the instance's new text at the edge of a selection got into it, and the next key deleted both.
    @Test func whatComesAtTheEdgeOfASelectionStaysOutside() {
        #expect(selected("one\n", "one\ntwo\n", "one\nnew\ntwo\n") == "one\n")
        #expect(selected("one\n", "one\n", "one\nnew\n") == "one\n")
        #expect(selected("two\n", "one\ntwo\n", "one\nnew\ntwo\n") == "two\n")
        #expect(selected("cat", "the cat sat", "the black cat sat") == "cat")
        #expect(selected("cat", "the cat sat", "the cat quietly sat") == "cat")
        #expect(selected("the cat sat", "the cat sat", "now the big cat sat down") == "the big cat sat")
    }

    /// A selected word that is only touched up stays selected, whole; one that is gone leaves nothing selected.
    @Test func aSelectedWordThatChanges() {
        #expect(selected("cafe", "the cafe, open", "the caf\u{e9}, open") == "caf\u{e9}")
        #expect(selected("cafe", "the cafe, open", "the cafe\u{301}, open") == "cafe\u{301}")
        #expect(selected("gate", "a gate,next", "a gate,anext") == "gate")
        #expect(selected("green", "the green gate", "the gate") == "")
        #expect(selected("green", "the green gate", "the azul gate") == "")
    }

    /// The bug: with every line end changed (the server does), or nearly every line, the caret landed thousands of lines away.
    @Test func inALongDocumentChangedEverywhereTheCaretKeepsItsLine() {
        let lines = (1...8000).map { "Line \($0) of the garden" }
        let old = lines.joined(separator: "\r\n") + "\r\n"
        #expect(after("5001 of", old, lines.joined(separator: "\n") + "\n").hasPrefix("5001 of"))
        #expect(after("5001 of", lines.joined(separator: "\n"), lines.map { $0 + " is new" }.joined(separator: "\n")).hasPrefix("5001 of"))
        let shifted = ["Added", "Added too"] + lines.map { $0 == "Line 4000 of the garden" ? $0 : "* " + $0 }
        #expect(after("5001 of", lines.joined(separator: "\n"), shifted.joined(separator: "\n")).hasPrefix("5001 of"))
    }

    /// The bug: an accent put on the letter before the caret sent it in front of the letter.
    @Test func anAccentOnTheLetterBeforeTheCaret() {
        #expect(TextChanges(from: "cafe is", to: "cafe\u{301} is").moved(4) == 5)
        #expect(TextChanges(from: "cafe", to: "cafe\u{301}").moved(4) == 5)
    }

    /// The bugs a second look found: an emoji put at the edge of a selected word was taken for a part of it, and with every
    /// selected word gone the line end after them stayed selected.
    @Test func onlyWordsThatWereSelectedAre() {
        #expect(selected("cat", "cat", "cat\u{1F642}") == "cat")
        #expect(selected("cat", "cat", "\u{1F642}cat") == "cat")
        #expect(selected("\u{1F642}", "a \u{1F642}\n", "a \u{1F642}\u{1F680}\n") == "\u{1F642}")
        #expect(selected("one\n", "one\n", "red\n") == "")
        #expect(selected(", one,", "a, one, b", "a, red, b") == "")
        #expect(selected(", ", "a, b", "a, c") == ", ")
    }

    /// The bug: with not one word left as it was, the caret of a long document went hundreds of lines away.
    @Test func withEveryWordTouchedTheCaretKeepsItsLine() {
        let words = (10001...18000).map { "w\($0)" }
        let old = words.joined(separator: "\n") + "\n"
        #expect(after("w15001", old, words.map { $0 + "s" }.joined(separator: "\n") + "\n").hasPrefix("w15001s"))
        let other = (1...8000).map { "\(90000 - $0) other" }
        #expect(after("w15001", old, other.joined(separator: "\n") + "\n").hasPrefix(other[5000]))
        #expect(TextChanges(from: "cafe", to: "cafe\u{301} now").moved(4) == 5)
        #expect(TextChanges(from: "cafe", to: "now cafe\u{301}").moved(4) == 9)
        #expect(selected("cafe", "cafe", "cafe\u{301} now") == "cafe\u{301}")
    }

    /// The bugs a third look found: a word that was split sent the caret back into it, and one much like the selected word,
    /// put in before it, was selected instead.
    @Test func ofSeveralWordsTheOneMostAlikeIsIt() {
        #expect(TextChanges(from: "cannot", to: "can not").moved(6) == 7)
        #expect(TextChanges(from: "he cannot go", to: "she can not go").moved(9) == 11)
        #expect(TextChanges(from: "cat", to: "ca\u{1F642}t").moved(3) == 5)
        #expect(TextChanges(from: "can not", to: "cannot").moved(5) == 4)
        #expect(selected("cannot", "cannot", "can not") == "can not")
        #expect(selected("cafe", "cafe", "cake cafe\u{301}") == "cafe\u{301}")
        #expect(selected("cafe", "cafe", "cafe\u{301} cake") == "cafe\u{301}")
        #expect(selected("cafe", "a cafe here", "the cake or cafe\u{301} there") == "cafe\u{301}")
    }

    /// The bugs a fourth look found: what was put into a split word got into a selection of half of it, and in one line of
    /// hundreds of words, each touched up, the place was lost.
    @Test func halfAWordAndAVeryLongLine() {
        for (half, at) in [("can", 0), ("not", 3)] {
            let new = "can really not"
            #expect((new as NSString).substring(with: TextChanges(from: "cannot", to: new).moved(NSRange(location: at, length: 3))) == half)
        }
        let old = Array(repeating: "cat", count: 1500).joined(separator: " "), new = Array(repeating: "cats", count: 1500).joined(separator: " ")
        let changes = TextChanges(from: old, to: new)
        #expect(changes.moved(4001) == 5001)
        #expect(changes.moved(NSRange(location: 4000, length: 3)) == NSRange(location: 5000, length: 4))
    }

    /// Whatever is changed around and in it, a selection begins and ends with words that were in it, all that are left.
    @Test func manyRandomSelections() {
        for round in 0..<4000 {
            var fresh = 0
            func word(uppercase: Bool = false) -> String {
                fresh += 1
                let letters = uppercase ? "ABCDEFGHIJKLMNOPQRSTUVWXYZ" : "abcdefghijklmnopqrstuvwxyz"
                return String((0..<7).map { _ in letters.randomElement()! }) + "\(fresh)"
            }
            let spaces = [" ", " ", " ", "\n", "\n\n", ", "]
            let words = (0..<Int.random(in: 1...30)).map { _ in (word: word(), space: spaces.randomElement()!) }
            let first = Int.random(in: 0..<words.count), last = Int.random(in: first..<words.count)
            var old = "", new = "", start = 0, end = 0, left: [(was: String, now: String)] = []
            for (n, item) in words.enumerated() {
                if n == first { start = old.utf16.count }
                old += item.word
                if n == last { end = old.utf16.count }
                old += item.space
                // In capitals, so that no new word is by chance like one that went: "xqyamqp16" was rightly taken for
                // "xqyacum6" touched up, and the test failed about once in 190 runs.
                for _ in 0..<[0, 0, 0, 1, 2].randomElement()! { new += word(uppercase: true) + spaces.randomElement()! }
                if Int.random(in: 0..<5) > 0 {
                    let now = item.word + (Int.random(in: 0..<8) == 0 ? "\u{301}" : "")      // touched up
                    new += now + (Int.random(in: 0..<8) == 0 ? spaces.randomElement()! : item.space)
                    if (first...last).contains(n) { left.append((item.word, now)) }
                }
            }
            let changes = TextChanges(from: old, to: new)
            if let word = left.randomElement() {                // a caret in a word that stays keeps its letter
                let within = Int.random(in: 1..<7)
                #expect(changes.moved((old as NSString).range(of: word.was).location + within) == (new as NSString).range(of: word.now).location + within)
            }
            let range = changes.moved(NSRange(location: start, length: end - start))
            let edges = CharacterSet(charactersIn: " ,\n")               // what was between two of them may stay
            let got = (new as NSString).substring(with: range).trimmingCharacters(in: edges)
            let whole = left.isEmpty ? "" : (new as NSString).substring(with: NSUnionRange(
                (new as NSString).range(of: left.first!.now), (new as NSString).range(of: left.last!.now)))
            if left.isEmpty { #expect(range.length == 0) }
            #expect(got == whole, "round \(round): \(old.debugDescription) [\(start)..<\(end)] \(new.debugDescription)")
            if got != whole { return }
        }
    }
}
