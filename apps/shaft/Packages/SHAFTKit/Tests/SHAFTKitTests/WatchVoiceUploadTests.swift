import Foundation
import Testing
@testable import SHAFTKit

/// What is said on the watch reaches the iPhone whole, whatever is lost on the way (issue 557): here with the iPhone's own
/// end (`WatchVoiceClips`).
struct WatchVoiceUploadTests {
    private let now = Date(timeIntervalSince1970: 0)

    private func sound(_ byte: UInt8, _ seconds: Double) -> Data { Data(repeating: byte, count: Int(seconds * 16_000) * 2) }

    private func next(_ upload: inout WatchVoiceUpload) throws -> WatchVoicePart {
        let part = upload.next(for: "example")
        return try #require(part)
    }

    /// Send what there is to send; what became whole on the iPhone.
    private func deliver(_ upload: inout WatchVoiceUpload, to clips: inout WatchVoiceClips) -> Data? {
        while let part = upload.next(for: "example") {
            switch clips.take(part, at: now) {
            case .more: #expect(upload.answered(part, WatchVoiceAnswer()) == .taken)
            case .whole(let pcm):
                #expect(upload.answered(part, WatchVoiceAnswer(text: "words")) == .words("words"))
                return pcm
            case .again: Issue.record("already whole")
            case .refused(let why): #expect(upload.answered(part, WatchVoiceAnswer(error: why)) == .again)
            }
        }
        return nil
    }

    @Test func aPartThatDidNotGetThereIsSentAgain() throws {
        var upload = WatchVoiceUpload(pcm: sound(1, 2), over: false), clips = WatchVoiceClips()
        #expect(deliver(&upload, to: &clips) == nil)
        upload.hear(sound(2, 2))
        // Lost on the way there, then on the way back.
        let lost = try next(&upload)
        #expect(upload.next(for: "example") == nil)
        #expect(upload.answered(lost, nil) == .unanswered)
        let taken = try next(&upload)
        #expect(taken == lost)
        #expect(clips.take(taken, at: now) == .more)
        #expect(upload.answered(taken, nil) == .unanswered)
        upload.hear(sound(3, 3))
        upload.end()
        #expect(deliver(&upload, to: &clips) == sound(1, 2) + sound(2, 2) + sound(3, 3))
    }

    @Test func wordsLostOnTheWayBackAreAskedForAgain() throws {
        var upload = WatchVoiceUpload(pcm: sound(1, 1), over: false), clips = WatchVoiceClips()
        upload.end()
        let last = try next(&upload)
        #expect(clips.take(last, at: now) == .whole(sound(1, 1)))
        #expect(upload.answered(last, nil) == .unanswered)
        let again = try next(&upload)
        #expect(clips.take(again, at: now) == .again)
        #expect(upload.answered(again, WatchVoiceAnswer(text: "words")) == .words("words"))
    }

    /// Bug (#663): End threw away what was being said. A part on its way then answers nobody, so all of it goes again.
    @Test(arguments: [false, true])
    func closingSendsAllThatWasSaid(partOnItsWay: Bool) throws {
        var upload = WatchVoiceUpload(pcm: sound(1, 4), over: false), clips = WatchVoiceClips()
        let first = try next(&upload)
        #expect(clips.take(first, at: now) == .more)
        if !partOnItsWay { #expect(upload.answered(first, WatchVoiceAnswer()) == .taken) }
        upload.endAtClose()
        #expect(deliver(&upload, to: &clips) == sound(1, 4))
        #expect(upload.answered(first, WatchVoiceAnswer()) == .stale)
    }

    @Test func goingOnAfterTheEndSendsAllOfItOnce() throws {
        var upload = WatchVoiceUpload(pcm: sound(1, 1), over: false), clips = WatchVoiceClips()
        upload.end()
        let last = try next(&upload)
        #expect(clips.take(last, at: now) == .whole(sound(1, 1)))
        upload.hear(sound(2, 1))
        #expect(upload.answered(last, nil) == .unanswered)
        upload.goOn()
        #expect(upload.answered(last, WatchVoiceAnswer(text: "late")) == .stale)
        upload.hear(sound(3, 1))
        let first = try next(&upload)
        #expect(upload.answered(last, WatchVoiceAnswer(text: "late")) == .stale)
        #expect(clips.take(first, at: now) == .more)
        #expect(upload.answered(first, WatchVoiceAnswer()) == .taken)
        upload.end()
        #expect(deliver(&upload, to: &clips) == sound(1, 1) + sound(2, 1) + sound(3, 1))
    }

    /// iOS ended the app, or a minute went by: the iPhone no longer has the beginning.
    @Test func anIPhoneThatForgotGetsItFromTheBeginning() {
        var upload = WatchVoiceUpload(pcm: sound(1, 2), over: false), clips = WatchVoiceClips()
        #expect(deliver(&upload, to: &clips) == nil)
        clips = WatchVoiceClips()
        upload.hear(sound(2, 2))
        upload.end()
        #expect(deliver(&upload, to: &clips) == sound(1, 2) + sound(2, 2))
    }

    @Test func aSecondRefusalIsFinalUnlessTheIPhoneWasSilentBetween() throws {
        var upload = WatchVoiceUpload(pcm: sound(1, 1), over: false)
        upload.end()
        let no = WatchVoiceAnswer(error: "no")
        func answer(_ answer: WatchVoiceAnswer?, _ outcome: WatchVoiceUpload.Outcome) throws {
            let part = upload.next(for: "example")
            let outcomeNow = upload.answered(try #require(part), answer)
            #expect(outcomeNow == outcome)
        }
        try answer(no, .again)
        try answer(nil, .unanswered)
        try answer(no, .again)
        try answer(no, .refused("no"))
    }

    /// An older iPhone app answers with nothing when asked again for the words of an utterance it had.
    @Test func anOlderIPhoneIsSentItOnceMore() throws {
        var upload = WatchVoiceUpload(pcm: sound(1, 1), over: false)
        upload.end()
        let last = try next(&upload)
        #expect(upload.answered(last, WatchVoiceAnswer()) == .again)
        let again = try next(&upload)
        #expect(again.utterance != last.utterance)
        #expect(again.pcm == last.pcm)
    }

    @Test func theLongestTurnStillFitsWhenItGoesOn() {
        var upload = WatchVoiceUpload(pcm: sound(1, 60), over: false), clips = WatchVoiceClips()
        upload.end()
        for _ in 0..<5_000 { upload.hear(sound(2, WatchVoiceTurn.frameS)) }
        upload.goOn()
        upload.end()
        #expect(deliver(&upload, to: &clips)?.count == Int((WatchVoiceTurn.longest + WatchVoiceTurn.preRoll) * 32_000))
    }
}
