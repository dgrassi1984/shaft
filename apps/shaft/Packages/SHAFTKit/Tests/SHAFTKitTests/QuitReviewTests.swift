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
        #expect(ContinuousClock.now - began < .seconds(3))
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
}
