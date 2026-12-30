import AVFoundation
import Foundation
import Testing
@testable import SHAFTKit

struct CoworkTests {
    @Test func addressingMatchesNamesNearEitherEnd() {
        let addressing = CoworkAddressing(names: ["marlow", "example"])
        #expect(addressing.request(in: "Marlo, ricordami domani.", at: 1) == "ricordami domani.")
        #expect(addressing.request(in: "mar, ricordami domani.", at: 1) == nil)
        #expect(addressing.request(in: "Senti Màrllow, ricordami domani.", at: 1) == "Senti ricordami domani.")
        #expect(addressing.request(in: "Ricordami, Marlow, domani.", at: 1) == "Ricordami, domani.")
        #expect(addressing.request(in: "Call me tomorrow, Example please.", at: 1) == "Call me tomorrow please.")
        #expect(addressing.request(in: "Puoi per favore Marlow ricordarmi di chiamare?", at: 1) == nil)
        #expect(addressing.request(in: "Marlow!", at: 1) == nil)
    }

    @Test func shortNamesRequireAnExactOrConfiguredSpelling() {
        let wisp = CoworkAddressing(names: ["wisp"])
        #expect(wisp.request(in: "I wish we could call.", at: 1) == nil)
        #expect(wisp.request(in: "Wisp, could we call?", at: 1) == "could we call?")
        #expect(wisp.request(in: "Wissp, could we call?", at: 1) == nil)
        let configured = CoworkAddressing(names: ["wisp"], acceptedSpellings: ["Whisp"])
        #expect(configured.request(in: "Whisp, could we call?", at: 1) == "could we call?")
    }

    @Test func addressingAcceptsConfiguredSpellingsAndPreservesTheRequest() {
        let addressing = CoworkAddressing(names: ["marlow"], acceptedSpellings: ["Tèius"])
        #expect(addressing.request(in: "TÈIUS,  Ricòrdami  domani, alle 9!  ", at: 1) == "Ricòrdami  domani, alle 9!  ")
        #expect(addressing.request(in: "Ricòrdami  domani,  Marlow!", at: 1) == "Ricòrdami  domani!")
        #expect(addressing.request(in: "Tell me tomorrow, Marlow.", at: 1) == "Tell me tomorrow.")
        #expect(addressing.request(in: "Marlox, serve una nota.", at: 1) == "serve una nota.")
        #expect(addressing.request(in: "Marllow, serve una nota.", at: 1) == "serve una nota.")
        #expect(addressing.request(in: "Malrwo, serve una nota.", at: 1) == nil)
        #expect(addressing.request(in: "Marlo, serve una nota.", at: 1) == "serve una nota.")
        #expect(addressing.request(in: "Marlowx, serve una nota.", at: 1) == "serve una nota.")
        #expect(CoworkAddressing(names: ["marlow"]).request(in: "TÈIUS, ricòrdami.", at: 1) == nil)
    }

    @Test func followUpIsTimedFromDelivery() {
        let addressing = CoworkAddressing(names: ["marlow"])
        let followUp = "  E anche  domani. "
        #expect(addressing.request(in: followUp, at: 10) == nil)
        #expect(addressing.request(in: followUp, at: 9, deliveredAt: 10) == nil)
        #expect(addressing.request(in: followUp, at: 10, deliveredAt: 10) == followUp)
        #expect(addressing.request(in: followUp, at: 17.9, deliveredAt: 10) == followUp)
        #expect(addressing.request(in: followUp, at: 18, deliveredAt: 10) == nil)
        #expect(addressing.request(in: " … ", at: 11, deliveredAt: 10) == nil)
        #expect(CoworkAddressing(names: ["marlow"], followUpS: 2)
            .request(in: followUp, at: 12, deliveredAt: 10) == nil)
    }

    @Test func smartPauseWaitsOnHangingWordsInTheSelectedLanguage() {
        #expect(SmartPause.endDelay(for: "alle nove e", language: .it) == 4.0)
        #expect(SmartPause.endDelay(for: "non so PERCHÉ, ", language: .it) == 4.0)
        #expect(SmartPause.endDelay(for: "could you take the", language: .en) == 4.0)
        #expect(SmartPause.endDelay(for: "could you take the", language: .it) == 1.2)
        #expect(SmartPause.endDelay(for: "alle nove", language: .it) == 1.2)
        #expect(SmartPause.endDelay(for: "and. ", language: .en) == 1.2)
        #expect(SmartPause.endDelay(for: "perché?", language: .it) == 1.2)
        #expect(SmartPause.endDelay(for: "um!", language: .en) == 1.2)
    }

    @Test func manualNeverEndsOnAPause() {
        #expect(SmartPause.endDelay(for: "finito.", language: .it, autoSend: false) == nil)
        #expect(SmartPause.endDelay(for: "alle nove e", language: .it, autoSend: false) == nil)
        #expect(SmartPause.endDelay(for: "alle nove e", language: .it, autoSend: true) == 4.0)
    }

    @Test func deliveryWaitsForAPossibleTag() {
        #expect(CoworkDelivery.parse("  ").0 == nil)
        #expect(CoworkDelivery.parse("[vo").0 == nil)
        #expect(CoworkDelivery.parse("[voice").0 == nil)
        #expect(CoworkDelivery.parse("[voice] ...").0 == .voice)
        #expect(CoworkDelivery.parse("[voice] ...").body == "...")
        #expect(CoworkDelivery.parse("  [NOTE]\n...").0 == .note)
        #expect(CoworkDelivery.parse("  [NOTE]\n...").body == "...")
        #expect(CoworkDelivery.parse("[done]").0 == .done)
        #expect(CoworkDelivery.parse("[done]").body == "")
        #expect(CoworkDelivery.parse("hello").0 == .note)
        #expect(CoworkDelivery.parse("hello").body == "hello")
        #expect(CoworkDelivery.parse("  [other] hello").body == "  [other] hello")
    }

    @Test func queueTracksRequestsAndIgnoresLateEvents() {
        var queue = CoworkQueue()
        let message = OutgoingMessage(mid: "first", text: "Call tomorrow.", mode: .queue, voice: true, cid: "cowork-1")
        queue.enqueue(message, created: 1)
        queue.enqueue(message, created: 2)
        #expect(queue.active.map(\.id) == ["first"])
        #expect(queue.active.first?.text == "Call tomorrow.")
        #expect(queue.active.first?.created == 1)
        #expect(queue.active.first?.state == .sending)

        queue.transition(id: "first", to: .queued)
        #expect(queue.active.first?.state == .queued)
        queue.transition(id: "first", to: .working)
        queue.transition(id: "first", to: .queued)
        #expect(queue.active.first?.state == .working)
        queue.transition(id: "first", to: .done(.voice, line: "Set."))
        queue.transition(id: "first", to: .failed(reason: "Late failure"))
        queue.transition(id: "unknown", to: .working)
        #expect(queue.active.isEmpty)
        #expect(queue.finished.map(\.state) == [.done(.voice, line: "Set.")])
    }

    @Test func queueKeepsFiveByCompletionOrder() {
        var queue = CoworkQueue()
        for i in 0..<7 {
            queue.enqueue(OutgoingMessage(mid: String(i), text: "Call"), created: TimeInterval(i))
        }
        queue.transition(id: "6", to: .failed(reason: "Offline"))
        #expect(queue.finished.first?.state == .failed(reason: "Offline"))
        for i in 1...5 {
            queue.transition(id: String(i), to: .done(.done, line: "Set."))
        }
        #expect(queue.active.map(\.id) == ["0"])
        #expect(queue.finished.map(\.id) == ["1", "2", "3", "4", "5"])
        queue.transition(id: "0", to: .done(.note, line: "Call confirmed."))
        #expect(queue.finished.map(\.id) == ["2", "3", "4", "5", "0"])
    }

    /// Saving a reply with a screen-only note must preserve the full text and its separate speech.
    @Test func assistantDeliveryAndAloudAreOptional() throws {
        let fields = #""key":"a1","k":1,"ts":"2026-12-14T09:00:00Z","content":"Set.\n\nRead this later.","activity":[],"incomplete":false,"docs":[],"answered":[],"opened":[],"last":true"#
        let decoder = SHAFTJSON.decoder()
        let withDelivery = Data(#"{\#(fields),"delivery":"voice","aloud":"Set."}"#.utf8)
        let withoutDelivery = Data("{\(fields)}".utf8)
        let tagged = try decoder.decode(AssistantItem.self, from: withDelivery)
        let ordinary = try decoder.decode(AssistantItem.self, from: withoutDelivery)
        #expect(tagged.delivery == "voice")
        #expect(tagged.content == "Set.\n\nRead this later.")
        #expect(tagged.aloud == "Set.")
        #expect(ordinary.delivery == nil)
        #expect(ordinary.aloud == nil)
    }

    @Test func threadLookupAndQueuedVoiceSendUseTheExistingClient() async throws {
        let server = StubServer { request in
            if request.path.hasSuffix("/cowork") {
                return .json(200, #"{"chat":{"id":"cowork-1","title":"Co-work 14 Dec"},"said":"Ready."}"#)
            }
            return .json(200, #"{"said":"Queued.","chat":"cowork-1","file":null}"#)
        }
        let thread = try await server.client.coworkThread(instance: "example")
        #expect(thread.id == "cowork-1")
        #expect(thread.title == "Co-work 14 Dec")
        let message = OutgoingMessage(mid: "request-1", text: "Call", mode: .queue, voice: true, cid: thread.id)
        _ = try await server.client.send("example", message)

        let requests = server.requests
        #expect(requests.map(\.method) == ["POST", "POST"])
        #expect(requests.map(\.path) == ["/app/v1/chat/example/cowork", "/app/v1/chat/example/send"])
        #expect(requests.first?.header("Content-Type") == "application/json")
        #expect(requests.first?.json?.isEmpty == true)
        let send = try #require(requests.last)
        let form = try ParsedMultipart(body: send.body, contentType: #require(send.header("Content-Type")))
        #expect(form.field("mid") == "request-1")
        #expect(form.field("mode") == "queue")
        #expect(form.field("voice") == "1")
        #expect(form.field("cid") == "cowork-1")
    }
}

#if os(macOS)
extension CoworkTests {
    @Test func onlySpokenVoiceRepliesOpenFollowUp() {
        #expect(CoworkDeliveryRoute.opensFollowUp(.voice, spoken: true))
        #expect(!CoworkDeliveryRoute.opensFollowUp(.voice, spoken: false))
        #expect(!CoworkDeliveryRoute.opensFollowUp(.done, spoken: true))
        #expect(!CoworkDeliveryRoute.opensFollowUp(.note, spoken: true))
    }

    @Test func manualDraftOnlyKeepsAddressedSegmentsAndExpiresAfterSixtySeconds() {
        var draft = CoworkManualDraft()
        let addressing = CoworkAddressing(names: ["wisp"])
        draft.append(addressing.request(in: "I wish we could call.", at: 0), at: 0)
        #expect(draft.text.isEmpty)
        draft.append(addressing.request(in: "Wisp, call tomorrow.", at: 1), at: 1)
        draft.append(addressing.request(in: "ambient words", at: 55), at: 55)
        #expect(draft.text == "call tomorrow.")
        draft.expire(at: 60.99)
        #expect(draft.text == "call tomorrow.")
        draft.expire(at: 61)
        #expect(draft.text.isEmpty)
        draft.append(addressing.request(in: "also next week", at: 63, deliveredAt: 62), at: 63)
        #expect(draft.text == "also next week")
        draft.noteAddressedWords(at: 100)
        draft.expire(at: 123)
        #expect(draft.text == "also next week")
        draft.expire(at: 160)
        #expect(draft.text.isEmpty)
    }

    @Test func playbackStopsForACommandOrSustainedSpeech() {
        var speech = CoworkSpeechInterruption(playbackStartedAt: 10)
        do { let stops = speech.shouldStop(for: .init(text: "stop", isFinal: true, at: 10, audio: 8...9), name: "wisp"); #expect(!stops) }
        do { let stops = speech.shouldStop(for: .init(text: "let", isFinal: false, at: 10.3, audio: 10...10.3), name: "wisp"); #expect(!stops) }
        do { let stops = speech.shouldStop(for: .init(text: "let me", isFinal: true, at: 10.7, audio: 10...10.7), name: "wisp"); #expect(!stops) }
        do { let stops = speech.shouldStop(for: .init(text: "say this", isFinal: false, at: 11.1, audio: 10.8...11.1),
                                  name: "wisp"); #expect(stops) }

        speech = CoworkSpeechInterruption(playbackStartedAt: 10)
        do { let stops = speech.shouldStop(for: .init(text: "hi", isFinal: true, at: 10.3, audio: 10...10.3), name: "wisp"); #expect(!stops) }
        do { let stops = speech.shouldStop(for: .init(text: "hello", isFinal: false, at: 11.2, audio: 11...11.2), name: "wisp"); #expect(!stops) }
        do { let stops = speech.shouldStop(for: .init(text: "Wisp!", isFinal: false, at: 11.3), name: "wisp"); #expect(stops) }
    }

    /// Issue 543: a long hum, or a cough written down as a word, stopped the reply and it never went on.
    @Test func aNoiseDoesNotStopPlayback() {
        var speech = CoworkSpeechInterruption(playbackStartedAt: 10)
        let hum = speech.shouldStop(for: .init(text: "Ehm", isFinal: false, at: 12, audio: 10.5...11.9), name: "wisp")
        #expect(!hum)
        let cough = HeardSound(during: 13...13.5, noise: 0.9, name: "cough", speech: 0.05)
        let word = TranscriptEvent(text: "Tosca", isFinal: false, at: 14.5, audio: 13...14.2)
        let coughed = speech.shouldStop(for: word, name: "wisp", sounds: [cough])
        #expect(!coughed)
        let said = speech.shouldStop(for: word, name: "wisp")
        #expect(said)
        let command = speech.shouldStop(for: .init(text: "basta", isFinal: false, at: 14.5, audio: 13...13.4), name: "wisp", sounds: [cough])
        #expect(command)
        for word in ["zitto", "no", "aspetta"] {                 // words people interrupt with count as without the cough
            var speech = CoworkSpeechInterruption(playbackStartedAt: 10)
            let stops = speech.shouldStop(for: .init(text: word, isFinal: false, at: 14.5, audio: 13...14.2), name: "wisp", sounds: [cough])
            #expect(stops)
        }
    }

    @Test(arguments: [
        "Example will tell you about the next steps we should take together now.",
        "Example will tell you about the best steps we should take together now.",
        "Example will tell you about the best plans we should take together now."
    ])
    func ownVoiceCannotInterruptFiveSecondsOfPlayback(heard: String) {
        var voice = CoworkOwnVoice()
        voice.started(1, text: "Example will tell you about the next steps we should take together now.", at: 10)
        var speech = CoworkSpeechInterruption(playbackStartedAt: 10)
        let event = TranscriptEvent(text: heard, isFinal: true, at: 15, audio: 10...15)
        do { let stops = speech.shouldStop(for: event, name: "example", ownVoice: voice); #expect(!stops) }
        let other = TranscriptEvent(text: "hello", isFinal: false, at: 15.2, audio: 15...15.2)
        do { let stops = speech.shouldStop(for: other, name: "example", ownVoice: voice); #expect(!stops) }
    }

    @Test func ownVoiceSayingItsNameAndBastaCannotInterruptPlayback() {
        var voice = CoworkOwnVoice()
        voice.started(1, text: "Example says basta and then goes on.", at: 10)
        voice.finished(1, at: 12.5)
        var speech = CoworkSpeechInterruption(playbackStartedAt: 10)
        for event in [
            TranscriptEvent(text: "Example says basta and then goes on.", isFinal: true, at: 12.5, audio: 10...12.5),
            TranscriptEvent(text: "Example", isFinal: true, at: 10.2, audio: 10...10.2),
            TranscriptEvent(text: "basta", isFinal: true, at: 11, audio: 10.8...11)
        ] {
            do { let stops = speech.shouldStop(for: event, name: "example", ownVoice: voice); #expect(!stops) }
        }
    }

    @Test(arguments: ["stop", "example", "basta", "fermati"])
    func ownVoiceDoesNotHideTheOperatorsCommand(command: String) {
        var voice = CoworkOwnVoice()
        voice.started(1, text: "The next steps are all ready to go now.", at: 10)
        voice.finished(1, at: 13)
        for heard in [command, "The next steps \(command) are all ready to go now."] {
            var speech = CoworkSpeechInterruption(playbackStartedAt: 10)
            let event = TranscriptEvent(text: heard, isFinal: true, at: 13, audio: 10...13)
            do { let stops = speech.shouldStop(for: event, name: "example", ownVoice: voice); #expect(stops) }
        }
    }

    @Test func ownVoiceDoesNotHideThreeConsecutiveOtherWords() {
        var voice = CoworkOwnVoice()
        voice.started(1, text: "The next steps are all ready to go now.", at: 10)
        voice.finished(1, at: 13)
        var speech = CoworkSpeechInterruption(playbackStartedAt: 10)
        let scattered = TranscriptEvent(text: "The best steps are quite ready to go tomorrow.",
                                        isFinal: true, at: 13, audio: 10...13)
        do { let stops = speech.shouldStop(for: scattered, name: "example", ownVoice: voice); #expect(!stops) }
        let together = TranscriptEvent(text: "The next steps let me speak are all ready to go now.",
                                       isFinal: true, at: 13, audio: 10...13)
        do { let stops = speech.shouldStop(for: together, name: "example", ownVoice: voice); #expect(stops) }
    }

    /// Bug: its own word misheard as three was three words of the operator's.
    @Test func ownVoiceMisheardDoesNotInterrupt() {
        var voice = CoworkOwnVoice()
        voice.started(1, text: "We had dinner together in the big room.", at: 10)
        voice.finished(1, at: 13)
        var speech = CoworkSpeechInterruption(playbackStartedAt: 10)
        let misheard = TranscriptEvent(text: "We had dinner to get her in a big zoo.", isFinal: true, at: 13, audio: 10...13)
        do { let stops = speech.shouldStop(for: misheard, name: "example", ownVoice: voice); #expect(!stops) }
        // Begun before the sentence, with no time for each word.
        let early = TranscriptEvent(text: misheard.text, isFinal: false, at: 13, audio: 9.9...13)
        do { let stops = speech.shouldStop(for: early, name: "example", ownVoice: voice); #expect(!stops) }
    }

    /// Bug: an answer given at once, that sounds like the last word it said, was taken for that word misheard.
    @Test(arguments: ["in the big zoo", "in the big rooms", "in the big yes"])
    func anAnswerThatSoundsLikeItsLastWordIsHeard(text: String) {
        var voice = CoworkOwnVoice()
        voice.started(1, text: "We had dinner together in the big room.", at: 10)
        voice.finished(1, at: 13)
        #expect(!voice.isOwn(TranscriptEvent(text: text, isFinal: true, at: 14, audio: 11.6...13.1)))
        #expect(voice.isOwn(TranscriptEvent(text: "in the big room", isFinal: true, at: 14, audio: 11.6...13.1)))
    }

    @Test func ownVoiceMatchKeepsUnmatchedWordsInHeardOrder() {
        var timeline = SpokenTimeline()
        timeline.started(1, text: "The next steps are ready now.", at: 10)
        timeline.finished(1, at: 12)
        let heard = "The NEW steps Let me speak are ready later."
        let event = TranscriptEvent(text: heard, isFinal: true, at: 12, audio: 10...12)
        let match = timeline.match(event, text: heard)
        #expect(match.others == ["new", "let", "me", "speak", "later"])
        #expect(match.longestOther == 3)
        #expect(match.matched == 4)
    }

    @Test func ownVoiceFromThePreviousSentenceIsStillRecognized() {
        var voice = CoworkOwnVoice()
        voice.started(1, text: "Example will check this now.", at: 10)
        voice.finished(1, at: 12)
        voice.started(2, text: "The next steps are ready.", at: 12)
        let late = TranscriptEvent(text: "check this now", isFinal: true, at: 14, audio: 11...12.1)
        #expect(voice.isOwn(late))
        var speech = CoworkSpeechInterruption(playbackStartedAt: 12)
        do { let stops = speech.shouldStop(for: late, name: "example", ownVoice: voice); #expect(!stops) }
    }

    @Test func ownVoiceDoesNotHideOneSecondOfOtherSpeech() {
        var voice = CoworkOwnVoice()
        voice.started(1, text: "The next steps are all ready to go now.", at: 10)
        var speech = CoworkSpeechInterruption(playbackStartedAt: 10)
        let first = TranscriptEvent(text: "hello", isFinal: false, at: 10.4, audio: 10...10.4)
        let second = TranscriptEvent(text: "hello there", isFinal: true, at: 11, audio: 10...11)
        do { let stops = speech.shouldStop(for: first, name: "example", ownVoice: voice); #expect(!stops) }
        do { let stops = speech.shouldStop(for: second, name: "example", ownVoice: voice); #expect(stops) }
    }

    @Test func ownVoiceWordsHeardMuchLaterBelongToTheOperator() {
        var voice = CoworkOwnVoice()
        voice.started(1, text: "Example will check this now.", at: 10)
        voice.finished(1, at: 12)
        let tail = TranscriptEvent(text: "check this now", isFinal: true, at: 14, audio: 11...12)
        let later = TranscriptEvent(text: "check this now", isFinal: true, at: 41, audio: 40...41)
        #expect(voice.isOwn(tail))
        #expect(!voice.isOwn(later))
        var speech = CoworkSpeechInterruption(playbackStartedAt: 40)
        do { let stops = speech.shouldStop(for: later, name: "example", ownVoice: voice); #expect(stops) }
    }

    @Test func ownVoiceMatchingKeepsThePlaybackBoundaryForCommands() {
        var voice = CoworkOwnVoice()
        voice.started(1, text: "We can continue.", at: 10)
        let event = TranscriptEvent(text: "stop We", isFinal: true, at: 10.4, audio: 9...10.4,
                                    words: [.init(text: "stop ", said: 9...9.5), .init(text: "We", said: 10...10.4)])
        var speech = CoworkSpeechInterruption(playbackStartedAt: 10)
        do { let stops = speech.shouldStop(for: event, name: "example", ownVoice: voice); #expect(!stops) }

        voice = CoworkOwnVoice()
        voice.started(1, text: "stop now", at: 10)
        let repeated = TranscriptEvent(text: "stop stop", isFinal: true, at: 10.4, audio: 9...10.4,
                                       words: [.init(text: "stop ", said: 9...9.5), .init(text: "stop", said: 10...10.4)])
        do { let stops = speech.shouldStop(for: repeated, name: "example", ownVoice: voice); #expect(!stops) }
    }

    @Test func ownVoiceTailDoesNotSwallowTheOperatorsAnswer() {
        var voice = CoworkOwnVoice()
        voice.started(1, text: "Example will check this now.", at: 10)
        voice.finished(1, at: 12)
        let answer = TranscriptEvent(text: "check this now tomorrow", isFinal: true, at: 13, audio: 11...12.6)
        #expect(!voice.isOwn(answer))
    }

    @Test func mishearingThePreviousSentenceCannotInterruptTheNext() {
        var voice = CoworkOwnVoice()
        voice.started(1, text: "Example will check this now.", at: 10)
        voice.finished(1, at: 12)
        voice.started(2, text: "Then we go on.", at: 12)
        let words: [TranscriptEvent.Word] = [.init(text: "sample ", said: 10...10.4), .init(text: "bill ", said: 10.4...10.8),
                                             .init(text: "wreck ", said: 10.8...11.2), .init(text: "Then", said: 12...12.2)]
        let late = TranscriptEvent(text: "sample bill wreck Then", isFinal: true, at: 12.4, audio: 10...12.2, words: words)
        var speech = CoworkSpeechInterruption(playbackStartedAt: 12)
        do { let stops = speech.shouldStop(for: late, name: "example", ownVoice: voice); #expect(!stops) }
        let volatile = TranscriptEvent(text: "sample bill wreck Then", isFinal: false, at: 12.4, audio: 10...12.2)
        do { let stops = speech.shouldStop(for: volatile, name: "example", ownVoice: voice); #expect(!stops) }
    }

    @Test func onlyThreadFailuresQualifyForAThreadRefresh() {
        #expect(APIError.http(status: 404, body: "").coworkThreadUnavailable)
        #expect(APIError.http(status: 409, body: "").coworkThreadUnavailable)
        #expect(APIError.server(status: 400, error: .init(code: "refused",
                                                         message: "that thread has ended: start a new one"))
            .coworkThreadUnavailable)
        #expect(APIError.server(status: 400, error: .init(code: "refused", message: "not a chat of example"))
            .coworkThreadUnavailable)
        #expect(!APIError.server(status: 400, error: .init(code: "refused", message: "nothing to send"))
            .coworkThreadUnavailable)
        #expect(!APIError.transport(code: -1, message: "Offline").coworkThreadUnavailable)
    }

    @Test func manualCaptureAccumulatesAndClearsVolatileWords() {
        var capture = CoworkCapture()
        capture.apply(TranscriptEvent(text: "Example, call", isFinal: true, at: 2, audio: 1...2))
        capture.apply(TranscriptEvent(text: "next", isFinal: false, at: 3, audio: 2...3))
        capture.apply(TranscriptEvent(text: "next week", isFinal: false, at: 4, audio: 2...4))
        #expect(capture.text == "Example, call next week")
        #expect(capture.take() == "Example, call next week")
        #expect(capture.text.isEmpty)

        capture.apply(TranscriptEvent(text: "next week", isFinal: true, at: 5, audio: 2...4))
        #expect(capture.text.isEmpty)
        capture.apply(TranscriptEvent(text: "different words", isFinal: true, at: 6, audio: 5...6))
        #expect(capture.text == "different words")
    }

    @Test func manualCommandsAreAddressedAndDoNotSendTheCommand() {
        let go = CoworkCapture.command(in: "call tomorrow. Example, go!", addressedTo: "example")
        #expect(go?.0 == .send)
        #expect(go?.remaining == "call tomorrow.")
        #expect(CoworkCapture.command(in: "Example, vai", addressedTo: "example")?.0 == .send)
        #expect(CoworkCapture.command(in: "Example, lascia stare", addressedTo: "example")?.0 == .clear)
        #expect(CoworkCapture.command(in: "example go tomorrow", addressedTo: "example") == nil)
        #expect(CoworkCapture.command(in: "go", addressedTo: "example") == nil)
        #expect(CoworkCapture.stopsSpeech("Fermati!", name: "example"))
        #expect(CoworkCapture.stopsSpeech("Example", name: "example"))
        #expect(!CoworkCapture.stopsSpeech("unstoppable", name: "example"))
    }

    @Test func lateResultsCannotPutAudioBeforeHoldBackIntoTheRequest() {
        var capture = CoworkCapture()
        capture.discard(before: 3)
        capture.apply(TranscriptEvent(text: "ambient", isFinal: false, at: 4, audio: 1...4))
        #expect(capture.text.isEmpty)
        capture.apply(TranscriptEvent(text: "ambient call", isFinal: true, at: 5, audio: 1...4, words: [
            .init(text: "ambient ", said: 1...2),
            .init(text: "call", said: 3...4),
        ]))
        #expect(capture.startedAt == 3)
        #expect(capture.take() == "call")
    }

    @Test func microphonePauseResumesAfterTwoContinuousSecondsOfNoInput() {
        var pause = CoworkInputPause()
        #expect(pause.update(otherApp: nil, at: 0) == nil)
        #expect(pause.update(otherApp: "Dictation App", at: 1) == "Dictation App")
        #expect(pause.update(otherApp: nil, at: 2) == "Dictation App")
        #expect(pause.update(otherApp: nil, at: 3.9) == "Dictation App")
        #expect(pause.update(otherApp: "Meeting App", at: 4) == "Meeting App")
        #expect(pause.update(otherApp: nil, at: 5) == "Meeting App")
        #expect(pause.update(otherApp: nil, at: 7) == nil)
    }

    @Test func pausedDeliveriesWaitAndBusyMicrophoneDowngradesThemToNotes() {
        for kind in CoworkDelivery.Delivery.allCases {
            let note = CoworkDeliveryRoute.deferAsNote(kind, microphoneBusy: true)
            #expect(CoworkDeliveryRoute.resolve(note, voiceReplies: true, paused: true,
                                                quietFor: 3, waitingFor: 5) == .wait)
            #expect(CoworkDeliveryRoute.resolve(note, voiceReplies: true, paused: false,
                                                quietFor: 3, waitingFor: 5) == .note)
        }
        // Voice Replies on: "done" is said, after the same quiet as a voice answer (a reminder heard only as a tick).
        #expect(CoworkDeliveryRoute.resolve(.done, voiceReplies: true, paused: false,
                                            quietFor: 0, waitingFor: 0) == .wait)
        #expect(CoworkDeliveryRoute.resolve(.done, voiceReplies: true, paused: false,
                                            quietFor: 2, waitingFor: 1) == .speak)
        #expect(CoworkDeliveryRoute.resolve(.done, voiceReplies: true, paused: false,
                                            quietFor: 2, waitingFor: 30) == .sound)
        #expect(CoworkDeliveryRoute.resolve(.done, voiceReplies: false, paused: false,
                                            quietFor: 0, waitingFor: 0) == .sound)
        #expect(CoworkDeliveryRoute.resolve(.voice, voiceReplies: true, paused: false,
                                            quietFor: 1.99, waitingFor: 29) == .wait)
        #expect(CoworkDeliveryRoute.resolve(.voice, voiceReplies: true, paused: false,
                                            quietFor: 2, waitingFor: 29) == .speak)
        #expect(CoworkDeliveryRoute.resolve(.voice, voiceReplies: true, paused: false,
                                            quietFor: 2, waitingFor: 30) == .note)
        #expect(CoworkDeliveryRoute.resolve(.voice, voiceReplies: false, paused: false,
                                            quietFor: 2, waitingFor: 2) == .note)
    }

    // Bug 2026-12-15 (1.0.6): in hold mode the microphone is off between holds, so the quiet a spoken reply waits on
    // was always 0; every done or voice reply waited 30 s and became a tick or a note, never read aloud.
    @Test func holdModeRepliesAreSpokenWithTheMicrophoneOffBetweenHolds() {
        let quiet = CoworkDeliveryRoute.quietFor(holdMode: true, keyDown: false, listening: false,
                                                 hearingWords: false, lastHeard: 100, now: 105)
        #expect(quiet == 5)
        #expect(quiet != 0)
        for kind in [CoworkDelivery.Delivery.done, .voice] {
            #expect(CoworkDeliveryRoute.resolve(kind, voiceReplies: true, paused: false,
                                                quietFor: quiet, waitingFor: 3) == .speak)
        }
        // Just let go, or the key held: not yet, and never while the operator talks.
        #expect(CoworkDeliveryRoute.quietFor(holdMode: true, keyDown: false, listening: false, hearingWords: false,
                                             lastHeard: 100, now: 101) < 2)
        #expect(CoworkDeliveryRoute.quietFor(holdMode: true, keyDown: true, listening: true, hearingWords: false,
                                             lastHeard: 0, now: 100) == 0)
        // Listening modes still need a working microphone that hears nothing.
        #expect(CoworkDeliveryRoute.quietFor(holdMode: false, keyDown: false, listening: false, hearingWords: false,
                                             lastHeard: 0, now: 100) == 0)
        #expect(CoworkDeliveryRoute.quietFor(holdMode: false, keyDown: false, listening: true, hearingWords: true,
                                             lastHeard: 0, now: 100) == 0)
        #expect(CoworkDeliveryRoute.quietFor(holdMode: false, keyDown: false, listening: true, hearingWords: false,
                                             lastHeard: 97, now: 100) == 3)
    }

    @Test func feedAssociatesRepliesWithTheirRequestIDs() throws {
        let wire = #"""
        {
          "instance": "example", "partial": false, "version": "2", "live": "3",
          "chat": null, "last": null, "archived": false, "earlier": 0, "queued": [],
          "pendingFeedback": [], "pendingEdits": [], "mids": ["first", "second", "third"],
          "canStop": true, "canEnd": false, "canClear": false,
          "reply": {"started":"2026-12-14T09:02:00Z","activity":[],"answer":"","watchMids":["third"]},
          "items": [
            {"type":"assistant","key":"a1","k":1,"ts":"2026-12-14T09:00:00Z","content":"First",
             "activity":[],"incomplete":false,"docs":[],"answered":[],"opened":[],"last":false,
             "watchMids":["first"],"delivery":"done"},
            {"type":"assistant","key":"a2","k":2,"ts":"2026-12-14T09:01:00Z","content":"Second",
             "activity":[],"incomplete":false,"docs":[],"answered":[],"opened":[],"last":true,
             "watchMids":["second"],"delivery":"voice"}
          ]
        }
        """#
        let feed = try SHAFTJSON.decoder().decode(Feed.self, from: Data(wire.utf8))
        #expect(feed.coworkReply(to: "first")?.content == "First")
        #expect(feed.coworkReply(to: "second")?.delivery == "voice")
        #expect(feed.coworkReply(to: "third") == nil)
        #expect(feed.coworkIsWorking(on: "third"))
        #expect(!feed.coworkIsWorking(on: "second"))
    }

    @Test func feedAssociatesBothCombinedMessagesWithOneTurn() throws {
        let wire = #"""
        {
          "instance": "example", "partial": false, "version": "2", "live": "3",
          "chat": null, "last": null, "archived": false, "earlier": 0, "queued": [],
          "pendingFeedback": [], "pendingEdits": [], "mids": ["first", "second"],
          "canStop": true, "canEnd": false, "canClear": false,
          "reply": {"started":"2026-12-14T09:02:00Z","activity":[],"answer":"","watchMids":["watch-third"]},
          "items": [
            {"type":"user","key":"u1","k":1,"ts":"2026-12-14T09:00:00Z","text":"Earlier",
             "mid":"earlier","interjected":false,"attachments":[],"edits":[],"deleted":[],"comments":[],"feedback":[]},
            {"type":"user","key":"u2","k":2,"ts":"2026-12-14T09:01:00Z","text":"First\n\nSecond",
             "mids":["first","second"],"interjected":false,"attachments":[],"edits":[],"deleted":[],"comments":[],
             "feedback":[]}ANSWER_ITEM
          ]
        }
        """#
        let answer = #"""
        ,{"type":"assistant","key":"a3","k":3,"ts":"2026-12-14T09:03:00Z","content":"Both",
          "activity":[],"incomplete":false,"docs":[],"answered":[],"opened":[],"last":true,
          "watchMids":["watch-third"],"delivery":"voice"}
        """#
        let decoder = SHAFTJSON.decoder()
        let working = try decoder.decode(Feed.self, from: Data(wire.replacingOccurrences(of: "ANSWER_ITEM", with: "").utf8))
        #expect(working.coworkIsWorking(on: "first"))
        #expect(working.coworkIsWorking(on: "second"))
        #expect(!working.coworkIsWorking(on: "earlier"))
        let complete = try decoder.decode(Feed.self, from: Data(wire.replacingOccurrences(of: "ANSWER_ITEM", with: answer).utf8))
        #expect(complete.coworkReply(to: "first")?.content == "Both")
        #expect(complete.coworkReply(to: "second")?.content == "Both")
        #expect(complete.coworkReply(to: "earlier") == nil)
        #expect(!complete.coworkIsWorking(on: "second"))
    }

    @Test @MainActor func coworkYieldsSynchronouslyToOtherSHAFTAudio() {
        let audio = IOSAudioUse()
        var yieldedTo: IOSAudioUse.Owner?
        #expect(audio.claimCowork { yieldedTo = $0 })
        #expect(audio.claim(.meeting))
        #expect(yieldedTo == .meeting)
        #expect(audio.owner == .meeting)
        #expect(!audio.claimCowork { _ in })
        audio.release(.meeting)
        #expect(audio.claimCowork { yieldedTo = $0 })
        audio.beginReadingAloud()
        #expect(yieldedTo == .readAloud)
        #expect(!audio.claimCowork { _ in })
        audio.endReadingAloud()
        #expect(audio.claimCowork { _ in })
    }

    // MARK: - Co-work Whisper refinement and per-segment audio capture

    @Test func refinementChoosesAddressedWhisperTextAndStripsInstanceName() {
        let addressing = CoworkAddressing(names: ["marlow", "Marlow"])
        let chosen = CoworkRefinement.resolve(
            whisper: "Marlow, ricordami domani alle nove.",
            fallback: "ricordami domani",
            kind: .addressed(at: 10, deliveredAt: nil),
            addressing: addressing
        )
        #expect(chosen == "ricordami domani alle nove.")

        // Follow-up within the delivery window keeps Whisper's full text without requiring the name.
        let followUp = CoworkRefinement.resolve(
            whisper: "E anche venerdì alle dieci.",
            fallback: "E anche venerdì",
            kind: .addressed(at: 15, deliveredAt: 10),
            addressing: addressing
        )
        #expect(followUp == "E anche venerdì alle dieci.")
    }

    @Test func refinementFallsBackToAppleTextWhenWhisperIsUnaddressedOrMissing() {
        let addressing = CoworkAddressing(names: ["marlow", "Marlow"])

        // Whisper dropped the instance name outside a follow-up window -> fall back to Apple's addressed text.
        #expect(CoworkRefinement.resolve(
            whisper: "Ricordami domani alle nove.",
            fallback: "ricordami domani",
            kind: .addressed(at: 30, deliveredAt: 10),
            addressing: addressing
        ) == "ricordami domani")

        // Whisper heard only the name and no request -> fall back.
        #expect(CoworkRefinement.resolve(
            whisper: "Marlow!",
            fallback: "ricordami domani",
            kind: .addressed(at: 10, deliveredAt: nil),
            addressing: addressing
        ) == "ricordami domani")

        // Timeout or server refusal (nil) or empty punctuation -> fall back.
        #expect(CoworkRefinement.resolve(
            whisper: nil,
            fallback: "ricordami domani",
            kind: .addressed(at: 10, deliveredAt: nil),
            addressing: addressing
        ) == "ricordami domani")
        #expect(CoworkRefinement.resolve(
            whisper: "  ...  ",
            fallback: "ricordami domani",
            kind: .addressed(at: 10, deliveredAt: nil),
            addressing: addressing
        ) == "ricordami domani")

        // Neither Whisper nor Apple yielded words -> nil (do not send).
        #expect(CoworkRefinement.resolve(
            whisper: nil,
            fallback: "   ",
            kind: .addressed(at: 10, deliveredAt: nil),
            addressing: addressing
        ) == nil)
    }

    @Test func refinementInHoldModeUsesWhisperDirectlyAndFallsBackOnFailure() {
        let addressing = CoworkAddressing(names: ["marlow", "Marlow"])

        // Hold-to-talk does not require the instance's name.
        #expect(CoworkRefinement.resolve(
            whisper: "Ricordami domani alle nove.",
            fallback: "Ricordami domani",
            kind: .direct,
            addressing: addressing
        ) == "Ricordami domani alle nove.")

        // Even if Apple missed a very short hold utterance entirely, Whisper's text is sent.
        #expect(CoworkRefinement.resolve(
            whisper: "Fallo pure.",
            fallback: "",
            kind: .direct,
            addressing: addressing
        ) == "Fallo pure.")

        // Timeout or refusal falls back to Apple's text.
        #expect(CoworkRefinement.resolve(
            whisper: nil,
            fallback: "Ricordami domani",
            kind: .direct,
            addressing: addressing
        ) == "Ricordami domani")
    }

    @Test func refinementInManualModeStripsSendCommandAndPreservesDraftPrefix() {
        let addressing = CoworkAddressing(names: ["example", "Example"])

        let refined = CoworkRefinement.resolve(
            whisper: "Call tomorrow at nine. Example, go!",
            fallback: "Call tomorrow.",
            kind: .manualCommand(instance: "example"),
            addressing: addressing
        )
        #expect(refined == "Call tomorrow at nine.")
        #expect(CoworkRefinement.combine(prefix: "First part.", segment: refined)
                == "First part. Call tomorrow at nine.")

        // If Whisper missed the send command, fall back to Apple's remainder.
        let fallback = CoworkRefinement.resolve(
            whisper: "Call tomorrow at nine.",
            fallback: "Call tomorrow.",
            kind: .manualCommand(instance: "example"),
            addressing: addressing
        )
        #expect(fallback == "Call tomorrow.")
        #expect(CoworkRefinement.combine(prefix: "Only prior draft.", segment: nil) == "Only prior draft.")
    }

    @Test func segmentAudioPreservesPreRollFromSegmentStartAndIsolatesHoldMode() throws {
        final class FakeClock: @unchecked Sendable {
            private let lock = NSLock()
            private var value: TimeInterval = 0
            func set(_ t: TimeInterval) { lock.withLock { value = t } }
            func now() -> TimeInterval { lock.withLock { value } }
        }
        func tone(seconds: Double) throws -> AVAudioPCMBuffer {
            let rate = Double(DictationClip.sampleRate)
            let frames = AVAudioFrameCount((seconds * rate).rounded())
            guard let format = AVAudioFormat(standardFormatWithSampleRate: rate, channels: 1),
                  let buffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: frames),
                  let ch = buffer.floatChannelData?[0] else {
                Issue.record("Failed to allocate test PCM buffer")
                throw CancellationError()
            }
            buffer.frameLength = frames
            for i in 0..<Int(frames) { ch[i] = 0.25 }
            return buffer
        }
        func wavDuration(_ wav: Data) -> Double {
            let dataBytes = UInt32(wav[40]) | (UInt32(wav[41]) << 8) | (UInt32(wav[42]) << 16) | (UInt32(wav[43]) << 24)
            return Double(dataBytes / 2) / Double(DictationClip.sampleRate)
        }

        let clock = FakeClock()
        let audio = CoworkSegmentAudio(preRollSeconds: 5.0, clock: { clock.now() })

        // Ambient audio before a discard boundary must not leak into the next segment.
        clock.set(1.5)
        audio.append(try tone(seconds: 0.5))
        audio.discard(before: 2.0)

        // Addressed utterance begins at t=3.0; first Apple result arrives at t=3.6.
        clock.set(3.5)
        audio.append(try tone(seconds: 0.5))
        clock.set(3.6)
        audio.beginSegment(from: 3.0 - 0.3)
        #expect(audio.hasActiveSegment)
        // Remaining utterance + SmartPause tail.
        clock.set(4.6)
        audio.append(try tone(seconds: 1.0))

        let addressedCapture = try #require(audio.takeCapture(at: 4.6))
        #expect(!audio.hasActiveSegment)
        let addressedWav = try #require(addressedCapture.finish())
        #expect(abs(wavDuration(addressedWav) - 1.5) < 0.05)

        // Hold mode: ambient audio before hold-down is dropped; capture runs from hold-down through release tail.
        clock.set(5.5)
        audio.append(try tone(seconds: 0.5))
        audio.beginImmediate(at: 6.0)
        clock.set(6.5)
        audio.append(try tone(seconds: 0.5))
        clock.set(7.2)
        audio.append(try tone(seconds: 0.7))

        let holdCapture = try #require(audio.takeCapture(at: 7.2))
        let holdWav = try #require(holdCapture.finish())
        #expect(abs(wavDuration(holdWav) - 1.2) < 0.05)

        // Disabled mode buffers nothing and produces no capture.
        audio.setEnabled(false)
        audio.beginImmediate(at: 8.0)
        clock.set(8.5)
        audio.append(try tone(seconds: 0.5))
        #expect(audio.takeCapture(at: 8.5) == nil)
    }
}
#endif
