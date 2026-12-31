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
        #expect(TextChanges(from: "a12b", to: "a\u{1F600}b").moved(2) == 1)
        #expect(TextChanges(from: "a12b", to: "a\r\nb").moved(2) == 1)
        #expect(TextChanges(from: "a123b", to: "a\r\n\u{301}b").moved(3) == 1)
    }

    /// Everything rewritten in a long document: told as one change rather than compared for minutes.
    @Test func aLongRewriteDoesNotTakeLong() {
        let old = String(repeating: "a\n", count: 100_000), new = String(repeating: "b\n", count: 100_000)
        let began = ContinuousClock.now
        #expect(applied(old, new) == new)
        #expect(ContinuousClock.now - began < .seconds(5))
    }
}
