import Testing
@testable import SHAFTKit

/// Each time the app is asked to quit, with fake pages and without the app.
@MainActor
struct AppQuitTests {
    @MainActor final class Fake {
        let turn = QuitReview.Turn()
        var unsaved = true
        var saves = true
        var began = 0
        var holdsSave = false               // the save goes on until it is let go
        var answers: Bool?                  // nil: the question stays up
        var questions: [[String]] = []
        var talking = false
        var typesDuringTalk = false
        var talkLimit: Duration?
        var keptTalk = 0
        var finished = 0
        var replies: [Bool] = []
        var quits = 0
        var reopened = 0

        func quit(limit: Duration = .seconds(5)) -> AppQuit {
            AppQuit(late: "still saving", limit: limit, steps: .init(
                pages: { [self] in
                    unsaved ? [QuitReview.Page(name: "a", turn: turn, settle: { [self] in
                        began += 1
                        while holdsSave { try? await Task.sleep(for: .milliseconds(5)) }
                        if saves { unsaved = false }
                        return unsaved ? "not saved" : nil
                    }, reopen: { [self] in reopened += 1 })] : []
                },
                ask: { [self] in
                    questions.append($0)
                    while answers == nil { try? await Task.sleep(for: .milliseconds(5)) }
                    return answers!
                },
                talk: { [self] in
                    guard talking else { return nil }
                    return { [self] limit in
                        talkLimit = limit
                        talking = false
                        if typesDuringTalk { unsaved = true }
                    }
                },
                keepTalk: { [self] in keptTalk += 1; talking = false }, finish: { [self] in finished += 1 },
                reply: { [self] in replies.append($0) }, quit: { [self] in quits += 1 }))
        }
    }

    private func until(_ done: @escaping @MainActor () -> Bool) async {
        for _ in 0..<400 where !done() { try? await Task.sleep(for: .milliseconds(5)) }
        #expect(done())
    }

    @Test func nothingToSaveGoesAtOnce() {
        let fake = Fake()
        fake.unsaved = false
        #expect(fake.quit().asked(byMac: false) == .now)
        #expect(fake.finished == 1)
    }

    /// The bug: a second ⌘Q while the pages were being saved skipped the question, and the text was lost.
    @Test func aSecondQuitWhileSavingIsIgnored() async {
        let fake = Fake()
        fake.saves = false
        fake.holdsSave = true
        let quit = fake.quit()
        #expect(quit.asked(byMac: false) == .no)
        await until { fake.began > 0 }
        #expect(quit.asked(byMac: false) == .no)
        fake.holdsSave = false
        await until { fake.questions.count == 1 }
        #expect(fake.quits == 0 && fake.finished == 0)
        fake.answers = false
        await until { !quit.running }
        #expect(fake.quits == 0 && fake.finished == 0 && fake.reopened > 0)
    }

    /// The bug: pressed with the question up, it quit at once.
    @Test func aSecondQuitDoesNotAnswerTheQuestion() async {
        let fake = Fake()
        fake.saves = false
        let quit = fake.quit()
        #expect(quit.asked(byMac: false) == .no)
        await until { !fake.questions.isEmpty }
        #expect(quit.asked(byMac: false) == .no)
        #expect(fake.finished == 0 && fake.questions.count == 1)
        fake.answers = true
        await until { fake.quits == 1 }
        #expect(quit.asked(byMac: false) == .now)
        #expect(fake.finished == 1)
    }

    /// Ignoring the second does not leave the app unable to quit.
    @Test func theFirstQuitEndsWithinItsLimitWhateverIsPressed() async {
        let fake = Fake()
        fake.holdsSave = true
        fake.answers = true
        let quit = fake.quit(limit: .milliseconds(100))
        let began = ContinuousClock.now
        for _ in 0..<5 { #expect(quit.asked(byMac: false) == .no) }
        await until { fake.quits == 1 }
        #expect(ContinuousClock.now - began < .seconds(20))
        #expect(fake.questions == [["a: still saving"]])
        fake.holdsSave = false
    }

    /// After Don't Quit, and after a quit that did not happen, the next one is a new one.
    @Test func theNextQuitStartsAfresh() async {
        let fake = Fake()
        fake.saves = false
        fake.answers = false
        let quit = fake.quit()
        _ = quit.asked(byMac: false)
        await until { !quit.running }
        fake.answers = true
        #expect(quit.asked(byMac: false) == .no)
        await until { fake.quits == 1 }
        quit.stayed()
        #expect(quit.asked(byMac: false) == .no)
        await until { fake.quits == 2 }
        #expect(fake.questions.count == 3)
    }

    @Test func aShutdownIsPutOffAndNeverAsks() async {
        let fake = Fake()
        fake.saves = false
        fake.talking = true
        let quit = fake.quit()
        #expect(quit.asked(byMac: true) == .later)
        await until { fake.replies == [true] }
        #expect(fake.questions.isEmpty && fake.finished == 1 && fake.quits == 0)
        #expect(fake.talkLimit == .seconds(3))
    }

    @Test func aShutdownDuringAQuitTakesItOver() async {
        let fake = Fake()
        fake.saves = false
        fake.holdsSave = true
        let quit = fake.quit()
        #expect(quit.asked(byMac: false) == .no)
        await until { fake.began > 0 }
        #expect(quit.asked(byMac: true) == .later)
        fake.holdsSave = false
        await until { fake.replies == [true] }
        #expect(fake.questions.isEmpty && fake.finished == 1 && fake.quits == 0)
    }

    @Test func aShutdownWithTheQuestionUpGoesOn() async {
        let fake = Fake()
        fake.saves = false
        let quit = fake.quit()
        _ = quit.asked(byMac: false)
        await until { !fake.questions.isEmpty }
        #expect(quit.asked(byMac: true) == .now)
        #expect(fake.finished == 1)
        #expect(!quit.running)                                  // the bug: the app then waited five seconds for nothing
        fake.answers = false
        try? await Task.sleep(for: .milliseconds(50))
        #expect(fake.finished == 1 && fake.replies.isEmpty && fake.quits == 0)
    }

    /// An alert is up and nothing can run: an ordinary quit is given up, not kept for when the alert is answered.
    @Test func aQuitThatCannotBeginIsGivenUp() async {
        let fake = Fake()
        let quit = fake.quit()
        #expect(quit.asked(byMac: false) == .no)
        #expect(!quit.held(for: .seconds(1)) && quit.running)
        #expect(quit.held(for: .seconds(1.5)) && !quit.running)
        try? await Task.sleep(for: .milliseconds(50))
        #expect(fake.unsaved && fake.quits == 0 && fake.finished == 0)
        #expect(quit.asked(byMac: false) == .no)
        await until { fake.quits == 1 }
        #expect(!quit.held(for: .seconds(9)))
    }

    @Test func theMacsQuitThatCannotBeginGoesOn() {
        let fake = Fake()
        let quit = fake.quit()
        _ = quit.asked(byMac: true)
        #expect(!quit.held(for: .seconds(1.5)))
        #expect(fake.replies == [true] && fake.finished == 1)
    }

    /// The bug: with a comment being written over it, the document underneath was not saved.
    @Test func aSheetDoesNotKeepTheDocumentFromBeingSaved() async {
        var saved = 0
        #expect(await QuitReview.settle(writing: "a comment") { saved += 1; return nil } == "a comment")
        #expect(saved == 1)
        #expect(await QuitReview.settle(writing: "a comment") { "not saved." } == "not saved. a comment")
        #expect(await QuitReview.settle(writing: nil) { nil } == nil)
    }

    /// Nothing can run (an alert is up): the Mac is answered all the same, once.
    @Test func aShutdownThatCannotBeSavedForIsAnsweredOnce() async {
        let fake = Fake()
        fake.talking = true
        let quit = fake.quit()
        #expect(quit.asked(byMac: true) == .later)
        quit.leave()
        #expect(fake.replies == [true] && fake.finished == 1 && fake.keptTalk == 1)
        try? await Task.sleep(for: .milliseconds(50))
        #expect(fake.replies == [true] && fake.finished == 1)
    }

    /// The bug: a page that never answered kept its own tab from closing, without a word.
    @Test func aPageThatDoesNotAnswerIsNotWaitedForWithoutEnd() async {
        let page = Fake()
        page.holdsSave = true
        var late: [String] = []
        let ask = { @MainActor in
            await within(.milliseconds(60), late: { late.append($0) }) {
                while page.holdsSave { try? await Task.sleep(for: .milliseconds(5)) }
                return "text"
            }
        }
        #expect(await ask() == nil && late.isEmpty)
        page.holdsSave = false
        await until { late == ["text"] }                        // told then: it can be opened to typing again
        #expect(await ask() == "text" && late == ["text"])
    }

    /// Another alert comes up once the saving has begun, and nothing goes on: the Mac is not kept waiting for it.
    @Test func aShutdownThatIsHeldHalfwayGoesOn() async {
        let fake = Fake()
        fake.holdsSave = true
        let quit = fake.quit(limit: .seconds(60))
        _ = quit.asked(byMac: false)
        await until { fake.began > 0 }
        #expect(!quit.watched && !quit.held(for: .seconds(600)) && quit.running)    // one's own goes on afterwards
        #expect(quit.asked(byMac: true) == .later)
        #expect(quit.watched && !quit.held(for: .seconds(2)) && quit.running)
        #expect(!quit.held(for: .seconds(68)) && !quit.running)
        #expect(fake.replies == [true] && fake.finished == 1)
        fake.holdsSave = false
        try? await Task.sleep(for: .milliseconds(100))
        #expect(fake.replies == [true] && fake.finished == 1 && fake.questions.isEmpty)
    }

    /// The bug: the first answer, come after the second, put the older text back over the newer.
    @Test func aLateAnswerDoesNotCountOnceAskedAgain() async {
        let texts = LatestAsked(), page = Fake()
        page.holdsSave = true
        var late: [String] = []
        let first = await texts.within(.milliseconds(30), asked: texts.next(), late: { late.append($0) }) {
            while page.holdsSave { try? await Task.sleep(for: .milliseconds(5)) }
            return "older"
        }
        #expect(first == nil)
        #expect(await texts.within(.seconds(2), asked: texts.next(), late: { late.append($0) }) { "newer" } == "newer")
        page.holdsSave = false
        try? await Task.sleep(for: .milliseconds(60))
        #expect(late.isEmpty)
    }

    /// The bug: after its last text the page was waited for again, without end. What it is asked still counts when it comes.
    @Test func aPageThatFallsSilentIsLeftAndItsAnswerStillCounts() async {
        let asks = PageAsks(patience: .milliseconds(60)), page = Fake()
        page.holdsSave = true
        var put = false, late = 0
        #expect(await !asks.answers(late: { late += 1 }) {
            put = await asks.ask {
                while page.holdsSave { try? await Task.sleep(for: .milliseconds(5)) }
                return true
            }
        })
        #expect(!put && late == 0)
        // The bug: what was never answered kept every later try from being made.
        #expect(await asks.answers { _ = await asks.ask { true } })
        page.holdsSave = false
        await until { late == 1 }
        #expect(put)
    }

    /// Offline the save takes long, but the page is not silent: that is waited for.
    @Test func aLongSaveIsNotASilentPage() async {
        let asks = PageAsks(patience: .milliseconds(30))
        #expect(await asks.answers {
            _ = await asks.ask { true }
            try? await Task.sleep(for: .milliseconds(150))
        })
    }

    /// The bug: a talk may take ten seconds to close, and what was typed in the meantime was lost without a question.
    @Test func whatIsTypedWhileTheTalkClosesIsSavedToo() async {
        for saves in [true, false] {
            let fake = Fake()
            fake.unsaved = false
            fake.saves = saves
            fake.talking = true
            fake.typesDuringTalk = true
            fake.answers = false
            let quit = fake.quit()
            _ = quit.asked(byMac: false)
            await until { !quit.running }
            #expect(fake.began > 0)
            #expect(fake.questions == (saves ? [] : [["a: not saved"]]))
            #expect(fake.quits == (saves ? 1 : 0))
        }
    }

    /// What Quit Anyway was said to is not asked about again once the talk is closed, and that look too has an end.
    @Test func theLookAfterTheTalkAsksOnlyWhatIsNewAndEnds() async {
        let fake = Fake()
        fake.saves = false
        fake.talking = true
        fake.answers = true
        let quit = fake.quit()
        _ = quit.asked(byMac: false)
        await until { fake.quits == 1 }
        #expect(fake.questions == [["a: not saved"]])

        let stuck = Fake()
        stuck.unsaved = false
        stuck.talking = true
        stuck.typesDuringTalk = true
        stuck.holdsSave = true
        stuck.answers = true
        let other = stuck.quit(limit: .milliseconds(50))
        let began = ContinuousClock.now
        _ = other.asked(byMac: false)
        await until { stuck.quits == 1 }
        #expect(ContinuousClock.now - began < .seconds(2) && stuck.questions == [["a: still saving"]])
        stuck.holdsSave = false
    }
}
