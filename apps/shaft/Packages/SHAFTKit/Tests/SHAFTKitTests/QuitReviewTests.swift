import Foundation
import Testing
@testable import SHAFTKit

/// Quitting with pages that hold something, without the app: each page is a fake.
@MainActor
struct QuitReviewTests {
    @MainActor final class Fake {
        let name: String
        var unsaved: Bool
        var saves = true                    // false: offline
        var stuck = false
        var open = true
        var takes: Duration = .zero
        var settled = 0

        init(_ name: String, unsaved: Bool = false) {
            self.name = name
            self.unsaved = unsaved
        }

        func type() { if open { unsaved = true } }

        var page: QuitReview.Page {
            QuitReview.Page(name: name, settle: { [self] in
                settled += 1
                while stuck { try? await Task.sleep(for: .milliseconds(5)) }
                if unsaved {
                    open = false
                    try? await Task.sleep(for: takes)
                    if saves { unsaved = false }
                }
                return unsaved ? "not saved" : nil
            }, reopen: { [self] in open = true })
        }
    }

    private func quit(_ fakes: [Fake], limit: Duration = .seconds(5), attended: Bool = true,
                      answer: Bool = false) async -> (quits: Bool, asked: [[String]]) {
        var asked: [[String]] = []
        let quits = await QuitReview.run({ fakes.map(\.page) }, limit: limit, late: "still saving",
                                         attended: { attended }, ask: { asked.append($0); return answer })
        return (quits, asked)
    }

    @Test func nothingHeldQuitsWithoutAsking() async {
        let got = await quit([])
        #expect(got.quits && got.asked.isEmpty)
    }

    @Test func everyPageIsSavedAndNobodyAsked() async {
        let pages = [Fake("a", unsaved: true), Fake("b", unsaved: true)]
        let got = await quit(pages)
        #expect(got.quits && got.asked.isEmpty)
        #expect(pages.allSatisfy { !$0.unsaved })
    }

    /// One question for all, and the pages take typing again when the app stays.
    @Test func whatWouldBeLostIsAskedOnceAndStaysWritable() async {
        let pages = [Fake("a", unsaved: true), Fake("b", unsaved: true), Fake("c", unsaved: true)]
        pages[0].saves = false
        pages[2].saves = false
        let got = await quit(pages)
        #expect(!got.quits)
        #expect(got.asked == [["a: not saved", "c: not saved"]])
        #expect(pages.allSatisfy { $0.open })
        let anyway = await quit(pages, answer: true)
        #expect(anyway.quits)
    }

    @Test func aPageThatNeverAnswersDoesNotHoldTheQuit() async {
        let stuck = Fake("a", unsaved: true)
        stuck.stuck = true
        let began = ContinuousClock.now
        let got = await quit([stuck, Fake("b", unsaved: true)], limit: .milliseconds(100))
        #expect(ContinuousClock.now - began < .seconds(20))
        #expect(!got.quits && got.asked == [["a: still saving"]])
        stuck.stuck = false
    }

    /// The Mac shuts down: saved if it can be in time, and never asked.
    @Test func aShutdownIsNotHeldUp() async {
        let offline = Fake("a", unsaved: true), stuck = Fake("b", unsaved: true), fine = Fake("c", unsaved: true)
        offline.saves = false
        stuck.stuck = true
        let got = await quit([offline, stuck, fine], limit: .milliseconds(100), attended: false)
        #expect(got.quits && got.asked.isEmpty)
        #expect(!fine.unsaved)
        stuck.stuck = false
    }

    /// The bug: a page that had let go was written in while another was still being saved, and the quit took that text.
    @Test func writtenInWhileAnotherIsSavedIsSavedToo() async {
        let first = Fake("a"), slow = Fake("b", unsaved: true)
        slow.takes = .milliseconds(100)
        let typing = Task {
            while slow.open { await Task.yield() }
            first.type()
        }
        let got = await quit([first, slow])
        await typing.value
        #expect(got.quits && got.asked.isEmpty)
        #expect(!first.unsaved && first.settled == 2)
    }

    /// The bug: with another page stuck there was no second look, and what was typed meanwhile was lost without a word.
    @Test func writtenInWhileAnotherIsStuckIsSavedToo() async {
        let first = Fake("a"), stuck = Fake("b", unsaved: true)
        stuck.stuck = true
        let typing = Task {
            while stuck.settled == 0 || first.settled == 0 { await Task.yield() }
            first.type()
        }
        let got = await quit([first, stuck], limit: .milliseconds(100), answer: true)
        await typing.value
        #expect(got.quits && got.asked == [["b: still saving"]])
        #expect(!first.unsaved)
        stuck.stuck = false
    }

    /// The bug: a page that closed only after Don't Quit stayed closed to typing.
    @Test func aPageThatClosesAfterTheAnswerIsOpenedAgain() async {
        let slow = Fake("a", unsaved: true)
        slow.stuck = true
        let got = await quit([slow], limit: .milliseconds(100))
        #expect(!got.quits)
        slow.stuck = false
        for _ in 0..<200 where slow.unsaved || !slow.open { try? await Task.sleep(for: .milliseconds(10)) }
        #expect(!slow.unsaved && slow.open)
    }

    @MainActor private final class Gate { var stuck = true }

    /// The bug: a review called off, whose page was still at it, opened the page while the next one had closed it.
    @Test func aReviewCalledOffLeavesThePageToTheNext() async {
        let turn = QuitReview.Turn()
        var open = true, saves = 0
        let gate = Gate()
        let page = QuitReview.Page(name: "a", turn: turn, settle: {
            saves += 1
            if saves <= 2 { while gate.stuck { try? await Task.sleep(for: .milliseconds(5)) } }
            open = false
            return nil
        }, reopen: { open = true })
        #expect(await !QuitReview.run({ [page] }, limit: .milliseconds(30), late: "late", attended: { true }, ask: { _ in false }))
        #expect(open)
        #expect(await QuitReview.run({ [page] }, late: "late", attended: { true }, ask: { _ in false }))
        gate.stuck = false
        try? await Task.sleep(for: .milliseconds(60))
        #expect(!open)
    }

    /// Called off too, the next one opens it again, whichever is done last.
    @Test func thePageIsOpenOnceBothAreCalledOff() async {
        let turn = QuitReview.Turn()
        var open = true
        let gate = Gate()
        let page = QuitReview.Page(name: "a", turn: turn, settle: {
            while gate.stuck { try? await Task.sleep(for: .milliseconds(5)) }
            open = false
            return nil
        }, reopen: { open = true })
        for _ in 0..<2 {
            #expect(await !QuitReview.run({ [page] }, limit: .milliseconds(30), late: "late", attended: { true }, ask: { _ in false }))
        }
        gate.stuck = false
        try? await Task.sleep(for: .milliseconds(60))
        #expect(open)
    }

    /// The bug: what the page had said was lost when it was asked again and did not answer in time.
    @Test func whatAPageSaidIsToldWhenItDoesNotAnswerAgain() async {
        var asked = 0, told: [String] = []
        let page = QuitReview.Page(name: "a", settle: {
            asked += 1
            if asked > 1 { try? await Task.sleep(for: .seconds(3)) }
            return "a comment"
        }, reopen: {})
        _ = await QuitReview.run({ [page] }, limit: .milliseconds(30), late: "late", attended: { true }, ask: { told = $0; return true })
        #expect(told == ["a: a comment"])
    }

    /// The bug: a comment being written was told twice, by its document and as a panel over the window.
    @Test func aSheetItsPageTellsOfIsToldOnce() async {
        let one = NSObject(), other = NSObject()
        func panel(_ window: NSObject) -> QuitReview.Page {
            .init(name: "window", sheet: .init(over: window, panel: window), settle: { "a panel is open" }, reopen: {})
        }
        let page = QuitReview.Page(name: "a", sheet: .init(over: one, panel: one, says: "a comment"), settle: { "a comment" }, reopen: {})
        let quiet = QuitReview.Page(name: "b", settle: { nil }, reopen: {})
        var told: [String] = []
        _ = await QuitReview.run({ [page, quiet, panel(one), panel(other)] }, late: "late", attended: { true }, ask: { told = $0; return true })
        #expect(told == ["a: a comment", "window: a panel is open"])
    }

    /// The bug: with the save of its document not done in time, the comment over it was not told at all.
    @Test func aSheetIsToldThoughItsPageIsStillSaving() async {
        let window = NSObject()
        let page = QuitReview.Page(name: "a", sheet: .init(over: window, panel: window, says: "a comment"), settle: {
            try? await Task.sleep(for: .seconds(3))
            return "a comment"
        }, reopen: {})
        var told: [String] = []
        _ = await QuitReview.run({ [page] }, limit: .milliseconds(30), late: "late", attended: { true }, ask: { told = $0; return true })
        #expect(told == ["a: late a comment"])
    }

    /// The bug: a sheet opened after Quit Anyway, in place of the one it was said to, was lost without a question.
    @Test func anotherSheetIsAskedAbout() async {
        let window = NSObject(), turn = QuitReview.Turn(), accepted = QuitReview.Accepted()
        var questions = 0
        func quit(_ page: QuitReview.Page) async {
            _ = await QuitReview.run({ [page] }, late: "late", accepted: accepted, attended: { true }, ask: { _ in questions += 1; return true })
        }
        func panel(_ sheet: NSObject) -> QuitReview.Page {
            .init(name: "w", sheet: .init(over: window, panel: sheet), settle: { "a panel" }, reopen: {})
        }
        func comment(_ sheet: NSObject) -> QuitReview.Page {
            .init(name: "a", turn: turn, sheet: .init(over: window, panel: sheet, says: "a comment"), settle: { "a comment" }, reopen: {})
        }
        for page in [panel, comment] {
            let first = NSObject()
            questions = 0
            await quit(page(first))
            await quit(page(first))
            #expect(questions == 1)
            await quit(page(NSObject()))
            #expect(questions == 2)
        }
    }
}
