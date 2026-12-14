import Foundation
import Testing
@testable import SHAFTKit

struct CoworkTests {
    @Test func addressingMatchesNamesNearEitherEnd() {
        let addressing = CoworkAddressing(names: ["thelos", "example"])
        #expect(addressing.request(in: "Telos, ricordami domani.", at: 1) == "ricordami domani.")
        #expect(addressing.request(in: "tes, ricordami domani.", at: 1) == nil)
        #expect(addressing.request(in: "Senti Tèllos, ricordami domani.", at: 1) == "Senti ricordami domani.")
        #expect(addressing.request(in: "Ricordami, Thelos, domani.", at: 1) == "Ricordami, domani.")
        #expect(addressing.request(in: "Call me tomorrow, Example please.", at: 1) == "Call me tomorrow please.")
        #expect(addressing.request(in: "Puoi per favore Thelos ricordarmi di chiamare?", at: 1) == nil)
        #expect(addressing.request(in: "Thelos!", at: 1) == nil)
    }

    @Test func addressingAcceptsConfiguredSpellingsAndPreservesTheRequest() {
        let addressing = CoworkAddressing(names: ["thelos"], acceptedSpellings: ["Tèius"])
        #expect(addressing.request(in: "TÈIUS,  Ricòrdami  domani, alle 9!  ", at: 1) == "Ricòrdami  domani, alle 9!  ")
        #expect(addressing.request(in: "Ricòrdami  domani,  Thelos!", at: 1) == "Ricòrdami  domani!")
        #expect(addressing.request(in: "Tell me tomorrow, Thelos.", at: 1) == "Tell me tomorrow.")
        #expect(addressing.request(in: "Thelox, serve una nota.", at: 1) == "serve una nota.")
        #expect(addressing.request(in: "Thellox, serve una nota.", at: 1) == "serve una nota.")
        #expect(addressing.request(in: "Thelso, serve una nota.", at: 1) == nil)
        #expect(addressing.request(in: "Thelo, serve una nota.", at: 1) == "serve una nota.")
        #expect(addressing.request(in: "Thelosx, serve una nota.", at: 1) == "serve una nota.")
        #expect(CoworkAddressing(names: ["thelos"]).request(in: "TÈIUS, ricòrdami.", at: 1) == nil)
    }

    @Test func followUpIsTimedFromDelivery() {
        let addressing = CoworkAddressing(names: ["thelos"])
        let followUp = "  E anche  domani. "
        #expect(addressing.request(in: followUp, at: 10) == nil)
        #expect(addressing.request(in: followUp, at: 9, deliveredAt: 10) == nil)
        #expect(addressing.request(in: followUp, at: 10, deliveredAt: 10) == followUp)
        #expect(addressing.request(in: followUp, at: 17.9, deliveredAt: 10) == followUp)
        #expect(addressing.request(in: followUp, at: 18, deliveredAt: 10) == nil)
        #expect(addressing.request(in: " … ", at: 11, deliveredAt: 10) == nil)
        #expect(CoworkAddressing(names: ["thelos"], followUpS: 2)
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

    @Test func assistantDeliveryIsOptional() throws {
        let fields = #""key":"a1","k":1,"ts":"2026-12-14T09:00:00Z","content":"Set.","activity":[],"incomplete":false,"docs":[],"answered":[],"opened":[],"last":true"#
        let decoder = SHAFTJSON.decoder()
        let withDelivery = Data(#"{\#(fields),"delivery":"voice"}"#.utf8)
        let withoutDelivery = Data("{\(fields)}".utf8)
        let tagged = try decoder.decode(AssistantItem.self, from: withDelivery)
        let ordinary = try decoder.decode(AssistantItem.self, from: withoutDelivery)
        #expect(tagged.delivery == "voice")
        #expect(tagged.content == "Set.")
        #expect(ordinary.delivery == nil)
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
        #expect(CoworkDeliveryRoute.resolve(.done, voiceReplies: true, paused: false,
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
}
#endif
