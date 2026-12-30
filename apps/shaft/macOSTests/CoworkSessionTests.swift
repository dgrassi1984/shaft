import AVFoundation
import Foundation
import Observation
import os
import SHAFTKit
import Testing

@MainActor
@Suite(.serialized)
struct CoworkSessionTests {
    @Observable
    @MainActor
    final class Pairing {
        var store: InstancesStore?
    }

    @Test func idleCoWorkTracksPairingAndWakesForTheEnabledDefault() async throws {
        let suite = "shaft-cowork-idle-\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        defaults.set(CoworkSession.Mode.hold.rawValue, forKey: "cowork.mode")
        let folder = FileManager.default.temporaryDirectory.appending(path: suite)
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = SetupStub()
        let store = InstancesStore(client: APIClient(credential: server.credential, session: server.session),
                                   outbox: try Outbox(directory: folder.appending(path: "outbox")),
                                   drafts: DraftStore(directory: folder.appending(path: "drafts")))
        defer { store.stop() }
        let file = folder.appending(path: "unsent.json")
        let item = CoworkUnsent.Item(text: "Unsent request", instance: "example", language: .en,
                                    credential: server.credential)
        CoworkUnsent(file: file).put(item, immediately: true)
        let pairing = Pairing()
        var reads = 0
        let system = TestCoworkSystem()
        let session = CoworkSession(defaults: defaults, system: system, unsentFile: file) {
            reads += 1
            return pairing.store
        }
        defer { session.shutdown() }
        session.startMonitoring()
        #expect(system.unsentNotifications == 1)
        #expect(!session.canRetry(item))
        let idleReads = reads
        try await Task.sleep(for: .milliseconds(1_100))
        #expect(reads == idleReads)

        pairing.store = store
        try await waitUntil { session.canRetry(item) }
        #expect(session.state == .off)
        defaults.set(true, forKey: "cowork.enabled")
        try await waitUntil { session.enabled && system.prepared == [.en] }
        defaults.set(false, forKey: "cowork.enabled")
        try await waitUntil { !session.enabled }
        #expect(system.starts == 0)
    }

    @Test func idleCoWorkRetriesAnUnsentWriteAfterStorageRecovers() async throws {
        try await withLiveSession(seedUnsent: true, waitForReady: false, enableForTest: false) { session, system, feed in
            let item = try #require(session.notSent.first)
            let file = feed.file
            try FileManager.default.removeItem(at: file)
            try FileManager.default.createDirectory(at: file, withIntermediateDirectories: false)
            session.discard(item)
            #expect(session.unsentStorageError)
            try FileManager.default.removeItem(at: file)
            try await waitUntil { !session.unsentStorageError }
            #expect(feed.persisted == session.notSent)
            #expect(feed.persisted.count == 1)
            #expect(system.starts == 0)
        }
    }

    @Test(arguments: CoworkSession.Mode.allCases)
    func talkRefusedWhileMicrophoneBusy(mode: CoworkSession.Mode) async throws {
        try await withLiveSession(mode: mode, configure: { $0.microphoneUser = "Phone" }, waitForReady: false) { session, system, _ in
            session.hold(true)
            session.hold(false)
            #expect(system.refusals == [CoworkSession.Pause.otherApp("Phone").message])
            #expect(system.starts == 0)
            #expect(!session.canCancelTalk)
        }
    }

    @Test(arguments: CoworkSession.Mode.allCases)
    func talkWhileCoworkIsOffCannotStartARequest(mode: CoworkSession.Mode) async throws {
        try await withLiveSession(mode: mode, waitForReady: false, enableForTest: false) { session, system, feed in
            session.hold(true)
            session.hold(false)
            try await Task.sleep(for: .milliseconds(100))
            #expect(session.state == .off)
            #expect(system.starts == 0)
            #expect(system.transcriber.stopped)
            #expect(system.cues.isEmpty)
            #expect(!session.canCancelTalk)
            #expect(session.notSent.isEmpty)
            #expect(session.queue.active.isEmpty)
            #expect(feed.sendCount == 0)
        }
    }

    @Test(arguments: CoworkSession.Mode.allCases)
    func missingModelRefusesAndKeepsFix(mode: CoworkSession.Mode) async throws {
        let problem = VoiceStartProblem(message: "Missing English model.", fix: .downloadModel(.en))
        try await withLiveSession(mode: mode, configure: { $0.startProblem = problem }, waitForReady: false) { session, system, _ in
            session.hold(true)
            session.hold(false)
            try await waitUntil { !system.refusals.isEmpty }
            #expect(system.refusals == [problem.message])
            #expect(session.startError == problem)
            #expect(!session.canCancelTalk)
            #expect(system.transcriber.stopped)
        }
    }

    @Test(arguments: CoworkSession.Mode.allCases)
    func pressRetriesFailedStartImmediately(mode: CoworkSession.Mode) async throws {
        try await withLiveSession(mode: mode, configure: {
            $0.startProblem = VoiceStartProblem(message: "Start failed.", fix: nil)
        }, waitForReady: false) { session, system, _ in
            session.hold(true)
            session.hold(false)
            try await waitUntil { session.startError != nil }
            #expect(!session.canCancelTalk)
            system.startProblem = nil
            session.hold(true)
            session.hold(false)
            try await Task.sleep(for: .milliseconds(500))
            #expect(session.flash == .heard)
            #expect(system.starts == 2)
        }
    }

    @Test func autoTapWaitsForMicrophone() async throws {
        try await withLiveSession(mode: .auto, configure: { $0.startDelay = .milliseconds(600) }, waitForReady: false) { session, system, _ in
            session.hold(true)
            session.hold(false)
            #expect(session.canCancelTalk)
            try await waitUntil { session.flash == .heard }
            #expect(system.refusals.isEmpty)
        }
    }

    @Test(arguments: CoworkSession.Mode.allCases)
    func releasedHoldBeforeReadyRefuses(mode: CoworkSession.Mode) async throws {
        try await withLiveSession(mode: mode, configure: { $0.startDelay = .seconds(2) }, waitForReady: false) { session, system, _ in
            session.hold(true)
            try await Task.sleep(for: .milliseconds(350))
            session.hold(false)
            #expect(system.refusals == ["The microphone was not ready yet. Wait for the sound, then speak."])
            #expect(!session.canCancelTalk)
            #expect(session.flash == nil)
        }
    }

    @Test func failedHoldStartDoesNotOpenLater() async throws {
        try await withLiveSession(mode: .hold, configure: {
            $0.startProblem = VoiceStartProblem(message: "Start failed.", fix: nil)
        }) { session, system, _ in
            session.hold(true)
            session.hold(false)
            try await waitUntil { session.startError != nil }
            session.hold(true)
            session.hold(false)
            try await waitUntil { system.refusals.count == 2 }
            system.startProblem = nil
            try await Task.sleep(for: .seconds(2))
            #expect(system.starts == 2)
            #expect(system.transcriber.stopped)
            #expect(!session.canCancelTalk)
        }
    }

    @Test func holdPreparesOnEnableAndLanguageChange() async throws {
        try await withLiveSession(mode: .hold, initiallyEnabled: true) { session, system, _ in
            try await Task.sleep(for: .milliseconds(100))
            #expect(system.prepared.isEmpty)
            session.setEnabled(false)
            session.setEnabled(true)
            try await waitUntil { system.prepared == [.en] }
            session.language = .it
            try await waitUntil { system.prepared == [.en, .it] }
            #expect(system.starts == 0)
        }
    }

    @Test func holdPreparationShowsMissingModelWithoutOpeningMicrophone() async throws {
        let problem = VoiceStartProblem(message: "Missing English model.", fix: .downloadModel(.en))
        try await withLiveSession(mode: .hold, configure: { $0.prepareProblem = problem }) { session, system, _ in
            try await waitUntil { session.startError == problem }
            #expect(system.starts == 0)
            #expect(system.refusals.isEmpty)
        }
    }

    @Test(arguments: [true, false])
    func stalePreparationCannotSetStartError(disable: Bool) async throws {
        let problem = VoiceStartProblem(message: "Missing English model.", fix: .downloadModel(.en))
        try await withLiveSession(mode: .hold, configure: {
            $0.prepareProblem = problem
            $0.prepareDelay = .milliseconds(500)
        }) { session, system, _ in
            try await waitUntil { system.prepared == [.en] }
            system.prepareProblem = nil
            if disable { session.setEnabled(false) }
            else { session.language = .it }
            try await Task.sleep(for: .milliseconds(750))
            #expect(session.startError == nil)
            #expect(system.starts == 0)
        }
    }

    /// A call that comes while the microphone is starting: the press is refused, never acknowledged as heard.
    @Test(arguments: CoworkSession.Mode.allCases)
    func callDuringMicrophoneStartRefuses(mode: CoworkSession.Mode) async throws {
        try await withLiveSession(mode: mode, configure: {
            $0.transcriber.startDelay = .milliseconds(300)
            $0.transcriber.onStart = { [weak system = $0] in Task { @MainActor in system?.microphoneUser = "Phone" } }
        }, waitForReady: false) { session, system, _ in
            session.hold(true)
            session.hold(false)
            try await waitUntil { !system.refusals.isEmpty }
            try await Task.sleep(for: .milliseconds(500))
            #expect(system.refusals == [CoworkSession.Pause.otherApp("Phone").message])
            #expect(!system.cues.contains(.heard))
            #expect(system.transcriber.stopped)
        }
    }

    /// Escape on a press that never listened, and "Try again" in settings, both lost what Manual had already heard.
    @Test(arguments: [true, false])
    func manualDraftSurvivesFailedStart(cancelling: Bool) async throws {
        try await withLiveSession { session, system, _ in
            system.transcriber.say("example first part", at: VoiceClock.now())
            try await waitUntil { session.canClearManually }
            system.startDelay = .seconds(1)
            system.transcriber.fail()
            try await waitUntil { session.startError != nil }
            if cancelling {
                session.hold(true)
                #expect(session.canCancelTalk)
                session.cancelTalk()
            } else {
                try await waitUntil { system.starts == 2 }
                session.prepareDictation()
            }
            #expect(session.canClearManually)
            try await waitUntil { session.showsBadge }
            session.sendNow()
            try await waitUntil { session.queue.active.first?.state == .queued }
            #expect(session.queue.active.first?.text == "first part")
        }
    }

    @Test func cancelTalkDiscardsRequestsInEveryMode() async throws {
        for mode in CoworkSession.Mode.allCases {
            try await checkCancellation(mode)
        }
    }

    @Test(arguments: [CoworkSession.Mode.auto, .hold])
    func anotherAppTakingMicrophoneDuringLongRequestSendsOnce(mode: CoworkSession.Mode) async throws {
        try await withLiveSession(mode: mode) { session, system, feed in
            if mode == .hold { session.hold(true) }
            try await waitUntil { session.showsBadge }
            let words = String(repeating: "these are my request words ", count: 40) + "last words"
            system.transcriber.say("example " + words, at: VoiceClock.now(), final: false)
            try await waitUntil { session.state == .hearing("are my request words last words") }
            system.microphoneUser = "Phone"
            try await waitUntil { session.queue.active.first?.state == .queued }
            #expect(session.queue.active.count == 1)
            #expect(session.queue.active.first?.text.hasSuffix(CoworkUnsent.cutOffLine) == true)
            #expect(session.queue.active.first?.text.contains(words) == true)
            try await Task.sleep(for: .seconds(1))
            #expect(session.queue.active.count == 1)
            #expect(feed.sendCount == 1)
        }
    }

    @Test func unaddressedSpeechIsDroppedOnInterruption() async throws {
        try await withLiveSession(mode: .auto) { session, system, feed in
            system.transcriber.say("unaddressed words", at: VoiceClock.now(), final: false)
            try await Task.sleep(for: .milliseconds(100))
            system.microphoneUser = "Phone"
            try await waitUntil { session.state == .paused(.otherApp("Phone")) }
            #expect(feed.sendCount == 0)
            #expect(feed.persisted.isEmpty)
        }
    }

    @Test func interruptionDuringHoldReleaseSendsOnce() async throws {
        try await withLiveSession(mode: .hold) { session, system, _ in
            try await beginHeldRequest(session, system: system)
            session.hold(false)
            #expect(session.canCancelTalk)
            system.microphoneUser = "Phone"
            try await waitUntil { session.queue.active.first?.state == .queued }
            #expect(session.queue.active.first?.text == "new request\n\n" + CoworkUnsent.cutOffLine)
            #expect(session.queue.active.count == 1)
        }
    }

    @Test func captureFailureSendsHeardWords() async throws {
        try await withLiveSession(mode: .auto) { session, system, _ in
            system.transcriber.say("example remember these words", at: VoiceClock.now(), final: false)
            try await waitUntil { session.flash == .heard }
            system.transcriber.fail()
            try await waitUntil { session.queue.active.first?.state == .queued }
            #expect(session.queue.active.first?.text == "remember these words\n\n" + CoworkUnsent.cutOffLine)
        }
    }

    @Test(arguments: [true, false])
    func interruptedRefinementSendsOnce(success: Bool) async throws {
        let answer = success ? SetupStub.Answer(200, #"{"text":"example refined words and"}"#)
            : SetupStub.Answer(503, #"{"error":{"code":"failed","message":"try again"}}"#)
        try await withLiveSession(mode: .auto, refine: true, transcription: answer) { session, system, feed in
            system.transcriber.say("example live words and", at: VoiceClock.now(), final: false)
            try await waitUntil { session.state == .hearing("live words and") }
            try system.recordAudio()
            system.microphoneUser = "Phone"
            try await waitUntil { session.queue.active.first?.state == .queued }
            let words = success ? "refined words and" : "live words and"
            #expect(session.queue.active.map(\.text) == [words + "\n\n" + CoworkUnsent.cutOffLine])
            try await Task.sleep(for: .seconds(1))
            #expect(feed.transcribeCount == 1)
            #expect(feed.sendCount == 1)
            #expect(session.queue.active.count == 1)
            #expect(feed.persisted.isEmpty)
            #expect(system.cues.filter { $0 == .sent }.count == 1)
        }
    }

    @Test func twoInterruptionsSendSeparateRequests() async throws {
        try await withLiveSession(mode: .auto) { session, system, feed in
            for (index, words) in ["first request and", "second request and"].enumerated() {
                system.transcriber.say("example " + words, at: VoiceClock.now(), final: false)
                try await waitUntil { session.state == .hearing(words) }
                system.transcriber.fail()
                try await waitUntil {
                    session.queue.active.count == index + 1 && session.queue.active.last?.state == .queued
                }
                try await waitUntil { session.showsBadge }
            }
            try await Task.sleep(for: .seconds(1))
            #expect(session.queue.active.map(\.text) == ["first request and", "second request and"].map {
                $0 + "\n\n" + CoworkUnsent.cutOffLine
            })
            #expect(Set(session.queue.active.map(\.id)).count == 2)
            #expect(feed.sendCount == 2)
            #expect(feed.persisted.isEmpty)
        }
    }

    @Test func screenLockSendsInterruptedRequestOnce() async throws {
        try await withLiveSession(mode: .auto) { session, system, feed in
            system.transcriber.say("example remember this and", at: VoiceClock.now(), final: false)
            try await waitUntil { session.state == .hearing("remember this and") }
            system.screenLocked = true
            try await waitUntil { session.state == .paused(.locked) && session.queue.active.first?.state == .queued }
            try await Task.sleep(for: .seconds(1))
            #expect(session.queue.active.map(\.text) == ["remember this and\n\n" + CoworkUnsent.cutOffLine])
            #expect(feed.sendCount == 1)
            #expect(feed.persisted.isEmpty)
        }
    }

    @Test(arguments: ["mode", "instance", "language", "clear"])
    func operatorChangeDiscardsAutoRequest(action: String) async throws {
        try await withLiveSession(mode: .auto) { session, system, feed in
            system.transcriber.say("example discard these words", at: VoiceClock.now(), final: false)
            try await waitUntil { session.state == .hearing("discard these words") }
            #expect(feed.persisted.count == 1)
            switch action {
            case "mode": session.mode = .manual
            case "instance": session.instance = "example-other"
            case "language": session.language = .it
            default: session.clear()
            }
            try await waitUntil { session.showsBadge }
            try await Task.sleep(for: .milliseconds(1500))
            #expect(session.queue.active.isEmpty)
            #expect(session.notSent.isEmpty)
            #expect(feed.persisted.isEmpty)
            #expect(feed.sendCount == 0)
        }
    }

    @Test func resetKeepsSendingRequestHiddenUntilItsAttemptEnds() async throws {
        try await withLiveSession(sendDelay: .seconds(3)) { session, system, feed in
            try await beginHeldRequest(session, system: system)
            session.hold(false)
            try await waitUntil { feed.sendCount == 1 }
            let sending = try #require(feed.persisted.first)
            try await beginHeldRequest(session, system: system)
            session.hold(false)
            try await waitUntil { session.queue.active.count == 2 }
            let waiting = try #require(feed.persisted.first { $0.id != sending.id })
            #expect(session.notSent.isEmpty)
            session.shutdown()
            #expect(session.notSent == [waiting])
            session.retry(sending)
            #expect(session.queue.active.isEmpty)
            try await waitUntil { session.notSent.contains(sending) }
            #expect(session.notSent.contains(waiting))
            #expect(session.queue.finished.isEmpty)
            #expect(feed.sendCount == 1)
        }
    }

    @Test func resetReleasesRequestsAwaitingRefinement() async throws {
        let answer = SetupStub.Answer(200, #"{"text":"refined words"}"#, hold: {
            try? await Task.sleep(for: .seconds(2))
        })
        try await withLiveSession(refine: true, transcription: answer) { session, system, feed in
            for count in 1...2 {
                try await beginHeldRequest(session, system: system)
                try system.recordAudio()
                session.hold(false)
                try await waitUntil { feed.transcribeCount == count }
            }
            let saved = feed.persisted
            #expect(saved.count == 2)
            #expect(session.notSent.isEmpty)
            session.shutdown()
            #expect(session.notSent == saved)
            try await Task.sleep(for: .milliseconds(100))
            #expect(session.notSent == saved)
            #expect(feed.sendCount == 0)
        }
    }

    @Test func manualDraftSurvivesMicrophoneInterruption() async throws {
        try await withLiveSession { session, system, _ in
            system.transcriber.say("example first part", at: VoiceClock.now())
            try await waitUntil { session.canClearManually }
            system.transcriber.say("example last part", at: VoiceClock.now(), final: false)
            try await waitUntil { session.state == .hearing("first part last part") }
            system.microphoneUser = "Phone"
            try await waitUntil { session.state == .paused(.otherApp("Phone")) }
            #expect(session.canClearManually)
            #expect(session.queue.active.isEmpty)
            system.microphoneUser = nil
            try await waitUntil { session.showsBadge }
            session.sendNow()
            try await waitUntil { session.queue.active.first?.state == .queued }
            #expect(session.queue.active.first?.text == "first part last part")
        }
    }

    @Test func finishRequestRacingBlockageSendsOnce() async throws {
        try await withLiveSession { session, system, _ in
            try await beginHeldRequest(session, system: system)
            system.microphoneUser = "Phone"
            session.hold(false)
            try await waitUntil { session.queue.active.first?.state == .queued }
            #expect(session.queue.active.first?.text == "new request\n\n" + CoworkUnsent.cutOffLine)
            #expect(session.queue.active.count == 1)
        }
    }

    @Test(arguments: [true, false])
    func operatorOffOrPauseDiscardsWords(off: Bool) async throws {
        try await withLiveSession(mode: .auto) { session, system, _ in
            system.transcriber.say("example discard these words", at: VoiceClock.now(), final: false)
            try await waitUntil { session.flash == .heard }
            if off { session.setEnabled(false) }
            else { session.pauseListening(until: Date().addingTimeInterval(60)) }
            #expect(session.queue.active.isEmpty)
            #expect(session.notSent.isEmpty)
        }
    }

    @Test func failedSendCanRetryTheSameMidAndAcceptanceRemovesIt() async throws {
        try await withLiveSession { session, system, feed in
            feed.failSend = true
            try await beginHeldRequest(session, system: system)
            session.hold(false)
            try await waitUntil { session.notSent.count == 1 }
            let item = try #require(session.notSent.first)
            #expect(session.queue.finished.first?.id == item.id)
            #expect(feed.persisted.first?.id == item.id)
            feed.failSend = false
            session.retry(item)
            try await waitUntil { session.queue.active.first?.state == .queued }
            #expect(session.queue.active.first?.id == item.id)
            #expect(session.notSent.isEmpty)
            #expect(feed.persisted.isEmpty)
            #expect(feed.sendCount == 2)
        }
    }

    @Test func restoredRequestsWaitForTheOperatorAndRefuseAnotherServer() async throws {
        try await withLiveSession(seedUnsent: true) { session, _, feed in
            #expect(session.notSent.count == 2)
            #expect(session.queue.active.isEmpty)
            let matching = try #require(session.notSent.first { session.canRetry($0) })
            let other = try #require(session.notSent.first { !session.canRetry($0) })
            session.retry(other)
            #expect(session.queue.active.isEmpty)
            session.retry(matching)
            try await waitUntil { session.queue.active.first?.state == .queued }
            #expect(session.queue.active.first?.id == matching.id)
            #expect(feed.persisted == [other])
            session.discard(other)
            #expect(feed.persisted.isEmpty)
        }
    }

    @Test func openingAndAnswerFinishOnlyAfterSpeech() async throws {
        try await withLiveSession { session, system, feed in
            let id = try await request(session, system: system, feed: feed)
            system.emit(.draft, text: "**[vo")
            system.emit(.draft, text: "ice]** Checking.")
            system.emit(.stepEnd, answer: false)
            try await waitUntil { system.sentences == ["Checking."] && system.sentenceWasHeard }
            system.finishSentence()
            system.emit(.toolStart)
            system.emit(.toolEnd)
            system.emit(.draft, text: "[voice] First. Second")
            try await waitUntil { system.sentences == ["Checking.", "First."] && system.sentenceWasHeard }
            feed.saved(id, body: "[voice] First. Second.")
            try await Task.sleep(for: .milliseconds(150))
            #expect(session.answers.isEmpty)
            system.finishSentence()
            try await waitUntil { system.sentences == ["Checking.", "First.", "Second."] && system.sentenceWasHeard }
            #expect(session.answers.isEmpty)
            system.finishSentence()
            try await waitUntil { session.answers.count == 1 }
            #expect(session.answers.first?.line == "First. Second.")
            #expect(session.answers.first?.route == .voice)
            #expect(system.wholeReplies.isEmpty)
        }
    }

    /// The saved answer includes a screen-only note that must stay out of both speech paths.
    @Test(arguments: [true, false])
    func savedNoteIsNeverSpoken(streamed: Bool) async throws {
        try await withLiveSession { session, system, feed in
            let id = try await request(session, system: system, feed: feed)
            let aloud = "First. Second."
            if streamed {
                system.emit(.draft, text: "[voice] " + aloud)
                system.emit(.stepEnd, answer: true)
                try await waitUntil { system.sentences == ["First."] && system.sentenceWasHeard }
            }
            feed.saved(id, body: aloud + "\n\nRead this later.", aloud: aloud, delivery: "voice")
            if streamed {
                try await waitUntil { system.streamEnded }
                system.finishSentence()
                try await waitUntil { system.sentences == ["First.", "Second."] && system.sentenceWasHeard }
            } else {
                try await waitUntil { system.wholeReplies == [aloud] && system.sentenceWasHeard }
            }
            system.finishSentence()
            try await waitUntil { session.answers.count == 1 }
            #expect(session.answers.first?.line == aloud)
            #expect(session.answers.first?.route == .voice)
            #expect(system.sentences == (streamed ? ["First.", "Second."] : []))
            #expect(system.wholeReplies == (streamed ? [] : [aloud]))
        }
    }

    @Test(arguments: ["untagged", "[note]", "[done]"])
    func nonVoiceWaitsForSavedAnswer(tag: String) async throws {
        try await withLiveSession { session, system, feed in
            let id = try await request(session, system: system, feed: feed)
            let body = tag + " Saved."
            system.emit(.draft, text: body)
            system.emit(.stepEnd, answer: true)
            system.emit(.end)
            try await Task.sleep(for: .milliseconds(100))
            #expect(system.sentences.isEmpty)
            feed.saved(id, body: body)
            if tag == "[done]" {
                try await waitUntil { system.wholeReplies == ["Saved."] && system.sentenceWasHeard }
                system.finishSentence()
            }
            try await waitUntil { session.answers.count == 1 }
            #expect(session.answers.first?.route == (tag == "[done]" ? .done : .note))
            #expect(system.sentences.isEmpty)
        }
    }

    @Test(arguments: [true, false])
    func ownVoiceCannotCutOffAReplyOrStartAFollowUp(streamed: Bool) async throws {
        try await withLiveSession(mode: .auto) { session, system, feed in
            let id = try await request(session, system: system, feed: feed)
            let body = "Example will check this now."
            if streamed {
                system.emit(.draft, text: "[voice] " + body)
                system.emit(.stepEnd, answer: true)
            } else {
                system.failStream()
                feed.saved(id, body: "[voice] " + body)
            }
            try await waitUntil { system.sentenceWasHeard && session.state == .speaking }
            let started = try #require(system.playbackStartedAt)
            if streamed { feed.saved(id, body: "[voice] " + body) }
            try await Task.sleep(for: .milliseconds(1250))
            system.transcriber.say(body, audio: started...VoiceClock.now(), final: false)
            try await Task.sleep(for: .milliseconds(100))
            #expect(session.state == .speaking)
            #expect(system.playbackStartedAt != nil)
            system.finishSentence()
            try await waitUntil { session.answers.count == 1 }
            #expect(session.answers.first?.route == .voice)

            // The last words can leak into the microphone even after the player has finished.
            system.transcriber.say("this now", at: VoiceClock.now())
            try await Task.sleep(for: .milliseconds(300))
            #expect(session.state == .listening)
            #expect(session.notSent.isEmpty)
            #expect(session.queue.active.isEmpty)
            #expect(feed.sendCount == 1)

            system.transcriber.say("another question", at: VoiceClock.now())
            try await waitUntil { feed.sendCount == 2 }
        }
    }

    @Test func ownVoiceDoesNotPreventTheOperatorsStopCommand() async throws {
        try await withLiveSession(mode: .auto) { session, system, feed in
            let id = try await request(session, system: system, feed: feed)
            system.emit(.draft, text: "[voice] The next steps are all ready to go now.")
            system.emit(.stepEnd, answer: true)
            try await waitUntil { system.sentenceWasHeard && session.state == .speaking }
            system.transcriber.say("stop", at: VoiceClock.now())
            try await waitUntil { system.playbackStartedAt == nil }
            feed.saved(id, body: "[voice] The next steps are all ready to go now.")
            try await waitUntil { session.answers.first?.route == .note }
            #expect(feed.sendCount == 1)
        }
    }

    @Test func interruptionBecomesANote() async throws {
        try await withLiveSession { session, system, feed in
            let id = try await request(session, system: system, feed: feed)
            system.emit(.draft, text: "[voice] First. Second.")
            system.emit(.stepEnd, answer: true)
            try await waitUntil { system.sentences == ["First."] && system.sentenceWasHeard }
            session.hold(true)
            session.cancelTalk()
            feed.saved(id, body: "[voice] First. Second.")
            try await waitUntil { session.answers.first?.route == .note }
            #expect(system.sentences == ["First."])
            #expect(system.wholeReplies.isEmpty)
        }
    }

    /// The app aborted here in 1.12.0: the whole answer had arrived and Co-work was still saying it when the operator
    /// pressed the Talk key (interruptLive read the live replies while it was writing them). A spoken "stop" takes
    /// the same way.
    @Test(arguments: [true, false])
    func interruptionAfterTheWholeAnswerArrivedBecomesANote(byKey: Bool) async throws {
        try await withLiveSession(mode: .auto) { session, system, feed in
            try await sayFirstOfASavedAnswer(session, system: system, feed: feed)
            if byKey {
                session.hold(true)
                session.cancelTalk()
            } else {
                system.transcriber.say("stop", at: VoiceClock.now())
            }
            try await waitUntil { session.answers.first?.route == .note }
            #expect(system.sentences == ["First."])
            #expect(system.wholeReplies.isEmpty)
        }
    }

    @Test func interruptionBeforeAnySoundSaysTheSavedAnswerWhole() async throws {
        try await withLiveSession { session, system, feed in
            try await sayFirstOfASavedAnswer(session, system: system, feed: feed)
            system.sentenceWasHeard = false          // as when the player was let in but made no sound
            session.hold(true)
            session.cancelTalk()
            try await waitUntil { system.wholeReplies == ["First. Second."] && system.sentenceWasHeard }
            system.finishSentence()
            try await waitUntil { session.answers.first?.route == .voice }
            #expect(system.sentences == ["First."])
        }
    }

    /// Leaves Co-work saying the first sentence of an answer the feed has already delivered whole.
    private func sayFirstOfASavedAnswer(_ session: CoworkSession, system: TestCoworkSystem, feed: LiveFeedStub) async throws {
        let id = try await request(session, system: system, feed: feed)
        system.emit(.draft, text: "[voice] First. Second.")
        system.emit(.stepEnd, answer: true)
        try await waitUntil { system.sentences == ["First."] && system.sentenceWasHeard }
        #expect(!system.streamEnded)
        feed.saved(id, body: "[voice] First. Second.")
        try await waitUntil { system.streamEnded }   // the session drops the stream as it takes the saved answer
        #expect(session.answers.isEmpty)
    }

    @Test func failedStreamUsesTheSavedAnswer() async throws {
        try await withLiveSession { session, system, feed in
            let id = try await request(session, system: system, feed: feed)
            system.failStream()
            feed.saved(id, body: "[voice] Saved.")
            try await waitUntil { system.wholeReplies == ["Saved."] && system.sentenceWasHeard }
            system.finishSentence()
            try await waitUntil { session.answers.count == 1 }
            #expect(session.answers.first?.route == .voice)
            #expect(system.sentences.isEmpty)
        }
    }

    @Test func secondRequestWaitsBehindEarlierDelivery() async throws {
        try await withLiveSession { session, system, feed in
            let first = try await request(session, system: system, feed: feed)
            try await beginHeldRequest(session, system: system)
            session.hold(false)
            try await waitUntil { session.queue.active.count == 2 }
            let second = try #require(session.queue.active.last?.id)
            system.emit(.draft, text: "[voice] First.")
            system.emit(.stepEnd, answer: true)
            try await waitUntil { system.sentences == ["First."] && system.sentenceWasHeard }
            feed.saved(first, body: "[voice] First.")
            feed.saved(second, body: "[voice] Second.")
            try await Task.sleep(for: .milliseconds(150))
            #expect(system.wholeReplies.isEmpty)
            system.finishSentence()
            try await waitUntil { system.wholeReplies == ["Second."] && system.sentenceWasHeard }
            system.finishSentence()
            try await waitUntil { session.answers.map(\.id) == [first, second] }
        }
    }

    /// The microphone's user is read in the background: a call that takes it pauses Co-work then, not at the next tick.
    @Test func anAppTakingTheMicrophonePausesAtOnce() async throws {
        try await withLiveSession { session, system, _ in
            system.microphoneUser = "Phone"
            system.onMicrophoneUser?()
            #expect(session.state == .paused(.otherApp("Phone")))
        }
    }

    @Test func waitingTickStartsAfterEightSecondsAndStopsAfterSpeechStarts() async throws {
        try await withLiveSession { session, system, feed in
            _ = try await request(session, system: system, feed: feed)
            let sent = try #require(session.queue.active.first?.created)
            session.updateWaitingSound(at: sent + 7)
            #expect(system.waitingTicks.isEmpty)
            session.updateWaitingSound(at: sent + 8)
            #expect(system.waitingTicks == [sent + 8])

            system.emit(.draft, text: "[voice] First.")
            system.emit(.stepEnd, answer: true)
            try await waitUntil { system.sentenceWasHeard }
            #expect(!system.waitingTickPlaying)
            system.finishSentence()
            session.updateWaitingSound(at: sent + 12)
            #expect(system.waitingTicks == [sent + 8])
        }
    }

    @Test func waitingTickGoesOnUntilTheVoiceIsHeard() async throws {
        try await withLiveSession { session, system, feed in
            _ = try await request(session, system: system, feed: feed)
            let sent = try #require(session.queue.active.first?.created)
            system.voiceIsLate = true
            system.emit(.draft, text: "[voice] First.")
            system.emit(.stepEnd, answer: true)
            try await waitUntil { !system.sentences.isEmpty }
            session.updateWaitingSound(at: sent + 8)
            #expect(system.waitingTicks == [sent + 8])
            system.voiceIsLate = false
            try await waitUntil { system.sentenceWasHeard }
            #expect(!system.waitingTickPlaying)
        }
    }

    /// A call that began after the last background reading: the answer is not said over it.
    @Test func aCallThatHasJustBegunHoldsTheAnswer() async throws {
        try await withLiveSession { session, system, feed in
            _ = try await request(session, system: system, feed: feed)
            system.voiceIsLate = true
            system.emit(.draft, text: "[voice] First.")
            system.emit(.stepEnd, answer: true)
            try await waitUntil { !system.sentences.isEmpty }
            system.justTaken = "Phone"
            system.voiceIsLate = false
            try await Task.sleep(for: .milliseconds(300))
            #expect(!system.sentenceWasHeard)
        }
    }

    @Test func waitingTickSkipsTalkAndKeepsTheNextDraft() async throws {
        try await withLiveSession { session, system, feed in
            _ = try await request(session, system: system, feed: feed)
            let due = try #require(session.queue.active.first?.created) + 8
            session.hold(true)
            try await waitUntil { session.flash == .heard }
            system.transcriber.say("new words", at: VoiceClock.now(), final: false)
            try await waitUntil { session.state == .hearing("new words") }
            session.updateWaitingSound(at: due)
            #expect(system.waitingTicks.isEmpty)
            session.cancelTalk()
            session.hold(false)

            let cues = system.cues
            session.updateWaitingSound(at: due)
            #expect(system.waitingTicks == [due])
            system.transcriber.say(".", audio: due...(due + 0.1))
            system.transcriber.say("example keep these words", at: VoiceClock.now(), final: false)
            try await waitUntil { session.state == .hearing("keep these words") }
            #expect(system.cues == cues + [.heard])
            #expect(!system.waitingTickPlaying)
            session.sendNow()
            try await waitUntil { session.queue.active.last?.text == "keep these words" }
        }
    }

    @Test func waitingTickSkipsPauseAndSwitchesOff() async throws {
        try await withLiveSession(mode: .hold) { session, system, feed in
            _ = try await request(session, system: system, feed: feed)
            let due = try #require(session.queue.active.first?.created) + 8
            session.pauseListening(until: Date().addingTimeInterval(60))
            session.updateWaitingSound(at: due)
            #expect(system.waitingTicks.isEmpty)
            session.pauseListening(until: nil)
            session.waitingSound = false
            session.updateWaitingSound(at: due)
            #expect(system.waitingTicks.isEmpty)
            session.waitingSound = true
            session.voiceReplies = false
            session.updateWaitingSound(at: due)
            #expect(system.waitingTicks.isEmpty)
            session.voiceReplies = true
            session.updateWaitingSound(at: due)
            #expect(system.waitingTicks == [due])
            session.setEnabled(false)
            #expect(!system.waitingTickPlaying)
            session.updateWaitingSound(at: due + 4)
            session.setEnabled(true)
            session.updateWaitingSound(at: due + 4)
            #expect(system.waitingTicks == [due])
        }
    }

    @Test func twoWaitingRequestsShareOneTick() async throws {
        try await withLiveSession { session, system, feed in
            _ = try await request(session, system: system, feed: feed)
            try await beginHeldRequest(session, system: system)
            session.hold(false)
            try await waitUntil { session.queue.active.count == 2 && session.queue.active.last?.state == .queued }
            let due = try #require(session.queue.active.last?.created) + 8
            session.updateWaitingSound(at: due)
            session.updateWaitingSound(at: due)
            #expect(system.waitingTicks == [due])
            session.updateWaitingSound(at: due + 4)
            #expect(system.waitingTicks == [due, due + 4])
        }
    }

    private func request(_ session: CoworkSession, system: TestCoworkSystem, feed: LiveFeedStub) async throws -> String {
        try await beginHeldRequest(session, system: system)
        session.hold(false)
        try await waitUntil { session.queue.active.count == 1 }
        let id = try #require(session.queue.active.first?.id)
        feed.running(id)
        try await waitUntil { system.stream != nil }
        return id
    }

    private func withLiveSession(mode: CoworkSession.Mode = .manual, seedUnsent: Bool = false, refine: Bool = false,
                                 transcription: SetupStub.Answer = .init(200, #"{"text":"refined words"}"#),
                                 sendDelay: Duration? = nil,
                                 configure: (TestCoworkSystem) -> Void = { _ in }, waitForReady: Bool = true,
                                 initiallyEnabled: Bool = false, enableForTest: Bool = true,
                                 _ test: (CoworkSession, TestCoworkSystem, LiveFeedStub) async throws -> Void) async throws {
        let suite = "shaft-cowork-live-\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        defaults.set("example", forKey: "cowork.instance")
        defaults.set(mode.rawValue, forKey: "cowork.mode")
        defaults.set(refine, forKey: VoicePreferences.refineDictationKey)
        let folder = FileManager.default.temporaryDirectory.appending(path: suite)
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = SetupStub()
        let unsentFile = folder.appending(path: "unsent.json")
        let feed = LiveFeedStub(file: unsentFile)
        if seedUnsent {
            let unsent = CoworkUnsent(file: unsentFile)
            unsent.put(CoworkUnsent.Item(text: "leftover words", instance: "example", language: .en,
                                        credential: server.credential), immediately: true)
            var other = server.credential
            other.baseURL = URL(string: "https://other.example.test")!
            unsent.put(CoworkUnsent.Item(text: "other words", instance: "example", language: .en,
                                        credential: other), immediately: true)
        }
        server.answer { request in
            switch request.path {
            case "/app/v1/instances":
                return .init(200, """
                    {"instances":[{"name":"example","state":"idle","since":"","model":"","usd_today":0,
                    "line":"","last":null,"replying":false,"unread":false,"next_cycle":"","voice_mode":"off"},
                    {"name":"example-other","state":"idle","since":"","model":"","usd_today":0,
                    "line":"","last":null,"replying":false,"unread":false,"next_cycle":"","voice_mode":"off"}],"badge":0}
                    """)
            case "/app/v1/chat/example/cowork":
                return .init(200, #"{"chat":{"id":"daily","title":"Co-work"}}"#)
            case "/app/v1/chat/example/send":
                feed.recordSend()
                if feed.failSend { return .init(500, #"{"error":{"code":"failed","message":"try again"}}"#) }
                return .init(200, #"{"said":"queued","chat":"daily","file":null}"#, hold: {
                    if let sendDelay { try? await Task.sleep(for: sendDelay) }
                })
            case "/app/v1/transcribe":
                feed.recordTranscription()
                return transcription
            case "/app/v1/chat/example/daily":
                return .init(200, feed.body, hold: { try? await Task.sleep(for: .milliseconds(20)) })
            default:
                return .init(404, #"{"error":{"code":"not_found","message":"no"}}"#)
            }
        }
        let store = InstancesStore(client: APIClient(credential: server.credential, session: server.session),
                                   outbox: try Outbox(directory: folder.appending(path: "outbox")),
                                   drafts: DraftStore(directory: folder.appending(path: "drafts")))
        defer { store.stop() }
        await store.refresh()
        let system = TestCoworkSystem()
        configure(system)
        defaults.set(initiallyEnabled, forKey: "cowork.enabled")
        let session = CoworkSession(defaults: defaults, system: system, unsentFile: folder.appending(path: "unsent.json")) { store }
        defer { session.shutdown() }
        if !initiallyEnabled, enableForTest { session.setEnabled(true) }
        session.startMonitoring()
        if waitForReady, mode != .hold { try await waitUntil { session.showsBadge } }
        try await test(session, system, feed)
    }

    private func checkCancellation(_ mode: CoworkSession.Mode) async throws {
        let suite = "shaft-cowork-\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        defaults.set("example", forKey: "cowork.instance")
        defaults.set(mode.rawValue, forKey: "cowork.mode")
        defaults.set(false, forKey: VoicePreferences.refineDictationKey)

        let folder = FileManager.default.temporaryDirectory.appending(path: suite)
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = SetupStub()
        server.answer { request in
            if request.path == "/app/v1/instances" {
                return .init(200, """
                    {"instances":[{"name":"example","state":"idle","since":"","model":"","usd_today":0,
                    "line":"","last":null,"replying":false,"unread":false,"next_cycle":"","voice_mode":"off"}],"badge":0}
                    """)
            }
            return .init(404, #"{"error":{"code":"not_found","message":"no"}}"#)
        }
        let store = InstancesStore(client: APIClient(credential: server.credential, session: server.session),
                                   outbox: try Outbox(directory: folder.appending(path: "outbox")),
                                   drafts: DraftStore(directory: folder.appending(path: "drafts")))
        defer { store.stop() }
        await store.refresh()
        try #require(store.instances.first?.name == "example")

        let system = TestCoworkSystem()
        let session = CoworkSession(defaults: defaults, system: system, unsentFile: folder.appending(path: "unsent.json")) { store }
        defer { session.shutdown() }
        session.setEnabled(true)
        session.startMonitoring()
        if mode != .hold {
            try await waitUntil { session.showsBadge }
        }

        session.hold(true)
        session.hold(false)
        #expect(session.canCancelTalk)
        try await waitUntil { session.flash == .heard }
        let spokenAt = VoiceClock.now()
        system.transcriber.say("example cancel these words", at: spokenAt)
        try await waitUntil { session.state == .hearing("example cancel these words") }
        #expect(session.canCancelTalk)
        session.cancelTalk()
        expectCancelled(session)
        #expect(system.cues == [.heard, .ended])

        // A final result for the cancelled audio arrives on the still-open continuous stream.
        if mode != .hold {
            system.transcriber.say("example cancel these words", at: spokenAt)
            try await Task.sleep(for: .milliseconds(100))
            expectCancelled(session)
            #expect(system.cues == [.heard, .ended])
        } else {
            try await waitUntil { system.transcriber.stopped }
            #expect(IOSAudioUse.shared.owner == nil)
        }

        // The next press starts a new request. Keep the key down past the tap threshold.
        try await beginHeldRequest(session, system: system)
        session.cancelTalk()
        session.hold(false)
        expectCancelled(session)
        #expect(system.cues == [.heard, .ended, .heard, .ended])

        if mode == .hold {
            try await waitUntil { system.transcriber.stopped }
            try await beginHeldRequest(session, system: system)
            session.hold(false)
            #expect(session.canCancelTalk)   // the 700 ms release tail
            session.cancelTalk()
            try await Task.sleep(for: .milliseconds(800))
            expectCancelled(session)
            #expect(IOSAudioUse.shared.owner == nil)
        }

        #expect(CoworkUnsent(file: folder.appending(path: "unsent.json")).items.isEmpty)
        #expect(!server.requests.contains { $0.path.hasSuffix("/send") })   // getting ready for the words is no request
    }

    private func beginHeldRequest(_ session: CoworkSession, system: TestCoworkSystem) async throws {
        session.hold(true)
        try await waitUntil { session.flash == .heard }
        system.transcriber.say("new request", at: VoiceClock.now())
        try await waitUntil { session.state == .hearing("new request") }
        try await Task.sleep(for: .milliseconds(350))
        #expect(session.canCancelTalk)
    }

    private func expectCancelled(_ session: CoworkSession) {
        #expect(!session.canCancelTalk)
        #expect(session.flash == nil)
        #expect(session.state == .listening)
        #expect(session.queue.active.isEmpty)
        #expect(session.queue.finished.isEmpty)
    }

    private func waitUntil(_ condition: () -> Bool, at source: SourceLocation = #_sourceLocation) async throws {
        let deadline = ContinuousClock.now + .seconds(5)
        while !condition(), ContinuousClock.now < deadline {
            try await Task.sleep(for: .milliseconds(10))
        }
        try #require(condition(), sourceLocation: source)
    }
}

private final class TestCoworkTranscriber: RecoverableTranscriptSource, @unchecked Sendable {
    private let lock = NSLock()
    private var onResult: (@Sendable (TranscriptEvent) -> Void)?

    private var onFailure: (@Sendable (String) -> Void)?

    /// Set before the session starts, then only read.
    var startDelay: Duration?
    var onStart: (@Sendable () -> Void)?

    var stopped: Bool { lock.withLock { onResult == nil } }

    func start(language: VoiceLanguage, onResult: @escaping @Sendable (TranscriptEvent) -> Void) async throws {
        lock.withLock { self.onResult = onResult }
    }

    func start(language: VoiceLanguage, onFailure: @escaping @Sendable (String) -> Void,
               onResult: @escaping @Sendable (TranscriptEvent) -> Void) async throws {
        onStart?()
        if let startDelay { try await Task.sleep(for: startDelay) }
        lock.withLock { self.onFailure = onFailure; self.onResult = onResult }
    }

    func fail() { lock.withLock { onFailure }?("microphone changed") }

    func stop() async { lock.withLock { onResult = nil; onFailure = nil } }

    func say(_ text: String, at: TimeInterval, final: Bool = true) {
        say(text, audio: at...at, final: final)
    }

    func say(_ text: String, audio: ClosedRange<TimeInterval>, final: Bool = true) {
        let deliver = lock.withLock { onResult }
        deliver?(TranscriptEvent(text: text, isFinal: final, at: VoiceClock.now(), audio: audio))
    }
}

@MainActor
private final class TestCoworkSystem: CoworkSystem {
    let transcriber = TestCoworkTranscriber()
    var cues: [CoworkCue] = []
    var refusals: [String] = []
    var prepared: [VoiceLanguage] = []
    var starts = 0
    var startDelay: Duration?
    var startProblem: VoiceStartProblem?
    var prepareProblem: VoiceStartProblem?
    var prepareDelay: Duration?

    func refuse(_ message: String) { refusals.append(message) }
    func prepareDictation(language: VoiceLanguage) async throws {
        prepared.append(language)
        let problem = prepareProblem
        if let prepareDelay { try? await Task.sleep(for: prepareDelay) }
        if let problem { throw problem }
    }
    var microphoneUser: String?
    var screenLocked = false
    var recordingMeeting: Bool { false }
    private var audioTap: (@Sendable (AVAudioPCMBuffer) -> Void)?

    func makeDictation(language: VoiceLanguage, mayPrompt: Bool,
                       onAudio: (@Sendable (AVAudioPCMBuffer) -> Void)?) async throws -> (any TranscriptSource, VoiceAudioGraph) {
        starts += 1
        if let startDelay { try await Task.sleep(for: startDelay) }
        if let startProblem { throw startProblem }
        audioTap = onAudio
        return (transcriber, VoiceAudioGraph(silent: true))
    }

    func recordAudio() throws {
        let format = DictationAudioCapture.targetFormat
        let buffer = try #require(AVAudioPCMBuffer(pcmFormat: format, frameCapacity: 8000))
        buffer.frameLength = 8000
        let channel = try #require(buffer.floatChannelData?[0])
        for index in 0..<8000 { channel[index] = 0.1 }
        let tap = try #require(audioTap)
        tap(buffer)
    }

    func acknowledge(_ cue: CoworkCue, instance: String, text: String) { cues.append(cue) }
    func endListening() { cues.append(.ended) }
    var stream: AsyncThrowingStream<ChatStreamEvent, Error>.Continuation?
    private var streamEnd = OSAllocatedUnfairLock(initialState: false)
    var streamEnded: Bool { streamEnd.withLock { $0 } }
    var sentences: [String] = []
    var wholeReplies: [String] = []
    var sentenceWasHeard = false
    private var playback: Task<Void, Never>?
    private var finish: (@MainActor (Bool, Bool) -> Void)?
    var onUtterance: (@MainActor (CoworkPlaybackEvent) -> Void)?
    var onMicrophoneUser: (@MainActor () -> Void)?
    /// What a look at this moment finds when the background reading is behind.
    var justTaken: String?
    func microphoneUserNow() -> String? { justTaken ?? microphoneUser }
    /// The sentence's voice is still on its way from the server.
    var voiceIsLate = false
    private var utteranceID = 0
    private(set) var playbackStartedAt: TimeInterval?

    func followReply(client: APIClient, target: ChatTarget) -> AsyncThrowingStream<ChatStreamEvent, Error> {
        let (events, continuation) = AsyncThrowingStream<ChatStreamEvent, Error>.makeStream()
        stream = continuation
        streamEnd = OSAllocatedUnfairLock(initialState: false)
        continuation.onTermination = { [streamEnd] _ in streamEnd.withLock { $0 = true } }
        return events
    }

    func emit(_ kind: ChatStreamEvent.Kind, text: String? = nil, answer: Bool? = nil) {
        var json: [String: Any] = ["seq": 1, "type": kind.rawValue, "reply": "reply"]
        if let text { json["text"] = text }
        if let answer { json["answer"] = answer }
        let event = try! JSONDecoder().decode(ChatStreamEvent.self, from: JSONSerialization.data(withJSONObject: json))
        stream?.yield(event)
        if kind == .end { stream?.finish() }
    }

    func failStream() { stream?.finish(throwing: URLError(.networkConnectionLost)) }

    private(set) var waitingTicks: [TimeInterval] = []
    private(set) var waitingTickPlaying = false

    func playWaitingTick(at now: TimeInterval) -> Bool {
        waitingTicks.append(now)
        waitingTickPlaying = true
        return true
    }

    func stopWaitingTick() { waitingTickPlaying = false }

    func playDone(onFinish: @escaping @MainActor () -> Void) { onFinish() }
    func speak(id: String, body: String, voice: String?, speed: Double, language: VoiceLanguage, client: APIClient,
               waitToPlay: @escaping @MainActor () async -> Bool, onFinish: @escaping @MainActor (Bool) -> Void) {
        wholeReplies.append(body)
        begin(body: body, waitToPlay: waitToPlay) { _, finished in onFinish(finished) }
    }

    func speakSentence(id: String, body: String, voice: String?, speed: Double, language: VoiceLanguage, client: APIClient,
                       waitToPlay: @escaping @MainActor () async -> Bool,
                       onFinish: @escaping @MainActor (Bool, Bool) -> Void) {
        sentences.append(body)
        begin(body: body, waitToPlay: waitToPlay, onFinish: onFinish)
    }

    private func begin(body: String, waitToPlay: @escaping @MainActor () async -> Bool,
                       onFinish: @escaping @MainActor (Bool, Bool) -> Void) {
        sentenceWasHeard = false
        finish = onFinish
        playback = Task {
            while voiceIsLate, !Task.isCancelled { try? await Task.sleep(for: .milliseconds(10)) }
            let admitted = await waitToPlay()
            guard !Task.isCancelled else { return }
            sentenceWasHeard = admitted
            if admitted {
                utteranceID += 1
                let now = VoiceClock.now()
                playbackStartedAt = now
                onUtterance?(.started(id: utteranceID, text: body, at: now))
            } else {
                finish = nil
                onFinish(false, false)
            }
        }
    }

    func finishSentence() {
        if playbackStartedAt != nil {
            onUtterance?(.finished(id: utteranceID, at: VoiceClock.now()))
            playbackStartedAt = nil
        }
        let callback = finish
        finish = nil
        callback?(true, true)
    }

    func stopOutput() {
        playback?.cancel()
        playbackStartedAt = nil
        finish = nil
    }
    func notify(id: String, target: ChatTarget, line: String) {}
    private(set) var unsentNotifications = 0
    func notifyUnsent() { unsentNotifications += 1 }
}

private final class LiveFeedStub: @unchecked Sendable {
    private let lock = NSLock()
    let file: URL
    private var failing = false
    private var sends = 0
    private var transcriptions = 0

    var sendCount: Int { lock.withLock { sends } }
    func recordSend() { lock.withLock { sends += 1 } }
    var transcribeCount: Int { lock.withLock { transcriptions } }
    func recordTranscription() { lock.withLock { transcriptions += 1 } }

    init(file: URL) { self.file = file }

    var failSend: Bool {
        get { lock.withLock { failing } }
        set { lock.withLock { failing = newValue } }
    }

    @MainActor var persisted: [CoworkUnsent.Item] { CoworkUnsent(file: file).items }

    private var reply: [String: Any]?
    private var items: [[String: Any]] = []

    func running(_ id: String) {
        lock.withLock {
            reply = ["started": "2026-12-01T10:00:00Z", "activity": [], "answer": "",
                     "watch_mids": [id]]                  // a server names no stream for a reply to the Mac
        }
    }

    func saved(_ id: String, body: String, aloud: String? = nil, delivery: String? = nil) {
        lock.withLock {
            reply = nil
            var item: [String: Any] = ["type": "assistant", "key": "a\(items.count)", "k": items.count,
                                       "ts": "2026-12-01T10:00:00Z", "content": body, "watch_mids": [id],
                                       "activity": [], "incomplete": false, "docs": [], "attachments": [],
                                       "answered": [], "opened": [], "last": true]
            if let aloud { item["aloud"] = aloud }
            if let delivery { item["delivery"] = delivery }
            items.append(item)
        }
    }

    var body: String {
        lock.withLock {
            let feed: [String: Any] = [
                "instance": "example", "partial": false, "version": "1", "live": "1",
                "reply": reply.map { $0 as Any } ?? NSNull(), "chat": NSNull(), "archived": false, "earlier": 0,
                "items": items, "queued": [], "last": NSNull(), "pending_feedback": [], "pending_edits": [], "mids": [], "can_stop": true, "can_end": true, "can_clear": true
            ]
            return String(decoding: try! JSONSerialization.data(withJSONObject: feed), as: UTF8.self)
        }
    }
}
