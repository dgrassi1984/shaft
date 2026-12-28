import AVFoundation
import Foundation
import Testing
@testable import SHAFTKit

struct MannerWiringTests {
    private static let phrase = SpokenManner.Phrase(
        text: "Aria, manda il file", pauseBeforeS: 0.8, ending: .rising, endingSt: 5.2,
        pitch: .higher, loudness: .louder, pace: .faster, stressed: ["manda", "file"],
        confidence: .high, readsAs: .question, readsAsConfidence: .medium
    )

    @Test func fittingIdenticalTextKeepsAllMeasurements() {
        let original = SpokenManner(phrases: [Self.phrase])
        #expect(original.fitted(to: Self.phrase.text) == original)
    }

    @Test func fittingWithoutTheOpeningNameClearsOnlyThePause() {
        let original = SpokenManner(phrases: [Self.phrase])
        var expected = Self.phrase
        expected.text = "manda il file"
        expected.pauseBeforeS = nil
        #expect(original.fitted(to: expected.text) == SpokenManner(phrases: [expected]))
    }

    @Test func fittingACorrectedWordKeepsOnlyTheStressThatStillMatches() {
        let original = SpokenManner(phrases: [Self.phrase])
        var expected = Self.phrase
        expected.text = "Aria, invia il file"
        expected.stressed = ["file"]
        #expect(original.fitted(to: expected.text) == SpokenManner(phrases: [expected]))
    }

    @Test func fittingAChangedLastWordClearsTheEndingAndReading() {
        let original = SpokenManner(phrases: [Self.phrase])
        var expected = Self.phrase
        expected.text = "Aria, manda il"
        expected.ending = nil
        expected.endingSt = nil
        expected.readsAs = nil
        expected.readsAsConfidence = nil
        expected.stressed = ["manda"]
        #expect(original.fitted(to: "Aria, manda il documento") == SpokenManner(phrases: [expected]))
    }

    @Test func fittingDropsAPhraseWhenMostOfItsWordsAreGone() {
        let removed = SpokenManner.Phrase(text: "apri subito quella cartella", ending: .falling, confidence: .high)
        let retained = SpokenManner.Phrase(text: "manda il file", ending: .rising, confidence: .high)
        let original = SpokenManner(phrases: [removed, retained])
        #expect(original.fitted(to: "apri e manda il file") == SpokenManner(phrases: [retained]))
    }

    @Test func fittingReturnsNilWhenNoMeasurementSurvives() {
        let endingOnly = SpokenManner.Phrase(text: "manda il file", ending: .rising, confidence: .high)
        let original = SpokenManner(phrases: [endingOnly])
        #expect(original.fitted(to: "manda il documento") == nil)
        #expect(original.fitted(to: "chiudi tutto") == nil)
    }

    @Test func fittingKeepsWhatWasSaidOfTheWholeTurnUnlessMostOfItIsGone() {
        var turn = SpokenManner.Shift()
        turn.pace = .slower
        turn.pacePct = -20
        let status = SpokenManner.NotCompared(loudness: .inputChanged)
        let original = SpokenManner(phrases: [Self.phrase], turn: turn, notCompared: status, unmeasured: 1)
        #expect(original.fitted(to: Self.phrase.text) == original)
        #expect(original.fitted(to: "chiudi tutto") == nil)
        let whole = SpokenManner(turn: turn, notCompared: status)
        #expect(whole.fitted(to: "Aria, manda il file") == whole)
    }

    @Test func fittingUsesTheSentSpellingAndInternalPunctuation() throws {
        let original = SpokenManner(phrases: [.init(text: "l'acqua è già qui", ending: .rising, confidence: .high)])
        let sent = "Ricorda che L’acqua, è già qui sul tavolo."
        let phrase = try #require(original.fitted(to: sent)?.phrases.first)
        #expect(phrase.text == "L’acqua, è già qui")
        #expect(sent.contains(phrase.text))
    }

    private static let capture: ClosedRange<TimeInterval> = 1...3
    private static let frames: [MannerAlignment.Frame] = (100...300).map { tick in
        let voiced = (110...161).contains(tick) || (211...280).contains(tick)
        return .init(at: Double(tick) / 100, level: voiced ? -20 : -75, voiced: voiced)
    }

    @Test(arguments: ["Manda il, file adesso", "Manda il file adesso"])
    func alignmentFindsThePauseWithOrWithoutPunctuation(_ text: String) throws {
        let words = try #require(MannerAlignment.align([.init(text: text, audio: Self.capture)], frames: Self.frames))
        try #require(words.count == 4)
        #expect(words.map(\.text).joined() == " " + text)
        #expect(words[1].said.upperBound == 1.61)
        #expect(words[2].said.lowerBound == 2.11)
        for word in words {
            #expect(Self.capture.contains(word.said.lowerBound))
            #expect(Self.capture.contains(word.said.upperBound))
        }
        for (previous, next) in zip(words, words.dropFirst()) {
            #expect(previous.said.upperBound <= next.said.lowerBound)
        }
    }

    @Test func alignmentJoinsWordTextsAcrossPiecesWithSingleSpaces() throws {
        let pieces = [SaidTurn.Piece(text: "  Manda  il", audio: 1...1.8),
                      SaidTurn.Piece(text: "file\tadesso ", audio: 2...3)]
        let words = try #require(MannerAlignment.align(pieces, frames: Self.frames))
        #expect(words.map(\.text).joined().trimmingCharacters(in: .whitespaces) == "Manda il file adesso")
    }

    @Test(arguments: ["a b", "Questo messaggio contiene molte più lettere di quante si possano dire qui"])
    func alignmentRejectsTextAtAnImplausiblePace(_ text: String) {
        #expect(MannerAlignment.align([.init(text: text, audio: Self.capture)], frames: Self.frames) == nil)
    }

    @Test func alignmentRequiresVoicedFrames() {
        let silent = Self.frames.map { MannerAlignment.Frame(at: $0.at, level: -75, voiced: false) }
        #expect(MannerAlignment.align([.init(text: "Manda il file", audio: Self.capture)], frames: silent) == nil)
    }

    /// The last 0.38 seconds of the tone glide, as in VoiceMannerTests.
    private func tone(endingHz: Double = 265) throws -> AVAudioPCMBuffer {
        let rate = 8_000.0
        let format = try #require(AVAudioFormat(standardFormatWithSampleRate: rate, channels: 1))
        let count = Int(1.6 * rate)
        let buffer = try #require(AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(count)))
        buffer.frameLength = AVAudioFrameCount(count)
        let channel = try #require(buffer.floatChannelData?[0])
        for index in 0..<count {
            let time = Double(index) / rate
            let age = time - 0.3
            let envelope = max(0, min(1, age / 0.018, (1.4 - time) / 0.018))
            let glide = max(0, time - 1.02)
            let cycles = 160 * age + (endingHz - 160) * glide * glide / (2 * 0.38)
            let phase = 2 * Double.pi * cycles
            channel[index] = Float(0.18 * envelope * (sin(phase) + 0.27 * sin(2 * phase) + 0.12 * sin(3 * phase)))
        }
        return buffer
    }

    private let firstTurn = SaidTurn(pieces: [.init(text: "Take that road", audio: 0.3...1.4)], endedAt: 1.4)

    @Test func listenerDoesNotKeepSoundHeardWhileOff() throws {
        let listener = MannerListener()
        listener.hear(try tone(), endingAt: 1.6)
        #expect(listener.manner(of: firstTurn) == nil)
        listener.enable(true)
        #expect(listener.manner(of: firstTurn) == nil)
    }

    @Test func listenerMeasuresARisingEndingWhenEnabled() throws {
        let listener = MannerListener()
        listener.enable(true)
        listener.hear(try tone(), endingAt: 1.6)
        let phrase = try #require(listener.manner(of: firstTurn)?.phrases.first)
        #expect(phrase.text == "Take that road")
        #expect(phrase.ending == .rising)
    }

    @Test func listenerUsesOnlyNewSoundWhenTheNextPieceOverlaps() throws {
        let listener = MannerListener()
        listener.enable(true)
        listener.hear(try tone(), endingAt: 1.6)
        try #require(listener.manner(of: firstTurn)?.phrases.first?.ending == .rising)

        listener.hear(try tone(endingHz: 160), endingAt: 3.8)
        let next = SaidTurn(pieces: [.init(text: "Again", audio: 0.3...3.6)], endedAt: 3.6,
                            answeringSpeechEndedAt: 1.4)
        let measured = try #require(listener.manner(of: next))
        let phrase = try #require(measured.phrases.first)
        #expect(measured.phrases.count == 1)
        #expect(phrase.text == "Again")
        #expect(phrase.ending == .level)
        // The pause is timed to the new sound. The old rise begins before the reply ended.
        #expect((phrase.pauseBeforeS ?? 0) >= 1.0)
    }

    @Test func listenerForgetsUnmeasuredSoundWhenSwitchedOffAndOn() throws {
        let listener = MannerListener()
        listener.enable(true)
        listener.hear(try tone(), endingAt: 1.6)
        listener.enable(false)
        listener.enable(true)
        #expect(listener.manner(of: firstTurn) == nil)
    }

    /// More stretches of voice than words: nothing is said of a turn whose text is not what was heard.
    @Test func listenerAbstainsWhenTextAndSoundDisagree() throws {
        let listener = MannerListener()
        listener.enable(true)
        for end in [1.6, 3.2, 4.8] { listener.hear(try tone(), endingAt: end) }
        let turn = SaidTurn(pieces: [.init(text: "Take that", audio: 0.3...4.6)], endedAt: 4.6)
        #expect(listener.manner(of: turn) == nil)
    }

    @Test func aVeryLongTurnSendsNoMorePhrasesThanTheServerTakes() throws {
        let listener = MannerListener()
        listener.enable(true)
        var pieces: [SaidTurn.Piece] = []
        for index in 1...50 {
            let end = 1.6 * Double(index)
            listener.hear(try tone(), endingAt: end)
            pieces.append(.init(text: "Take that road.", audio: (end - 1.3)...(end - 0.2)))
        }
        let manner = try #require(listener.manner(of: SaidTurn(pieces: pieces, endedAt: 79.8)))
        #expect(manner.phrases.count == MannerListener.mostPhrases)
    }

    @Test func aWatchClipSaysWhenItBeganOverTheReply() throws {
        let part = WatchVoicePart(instance: "example", utterance: UUID(), index: 0, last: true, pcm: Data([0, 0]), over: true)
        #expect(WatchVoicePart(part.dictionary) == part)
        var older = part.dictionary
        older["over"] = nil
        #expect(try #require(WatchVoicePart(older)).over == false)
    }

    @Test func coworkKnowsWhenItsOwnVoiceWasPlaying() {
        var voice = CoworkOwnVoice()
        voice.started(1, text: "Fatto.", at: 10)
        voice.finished(1, at: 11)
        #expect(voice.played(until: 20).contains { $0.contains(11.3) })
        #expect(!voice.played(until: 20).contains { $0.contains(13) })
    }

    private func transcript(_ text: String, at: TimeInterval, audio: ClosedRange<TimeInterval>? = nil,
                            final: Bool = true) -> VoiceInput {
        .transcript(TranscriptEvent(text: text, isFinal: final, at: at, audio: audio))
    }

    private func reply(_ kind: ChatStreamEvent.Kind, at: TimeInterval, text: String? = nil) -> VoiceInput {
        .stream(ChatStreamEvent(seq: 0, type: kind, reply: "reply-1", text: text), at: at)
    }

    private func speakingTurn() throws -> VoiceTurn {
        var turn = VoiceTurn(tuning: testTuning, language: .en, instanceName: "Example", chunker: { TestChunker() })
        let sent = turn.run(.start(at: 0), transcript("What is the weather?", at: 1.5), .tick(at: 2.5))
        try #require(sent.contains(.send(text: "What is the weather?")))
        _ = turn.takeSaid()
        _ = turn.run(reply(.draft, at: 3, text: "It is sunny in Milan. "), .speechStarted(id: 1, at: 3.1))
        try #require(turn.state == .speaking)
        return turn
    }

    @Test func takeSaidReturnsPiecesAndTimingOnceAfterSend() throws {
        var turn = try speakingTurn()
        _ = turn.run(reply(.end, at: 3.8), .speechFinished(id: 1, at: 4))
        try #require(turn.state == .listening)
        let actions = turn.run(transcript("Check", at: 5.5, audio: 5...5.5),
                               transcript("Rome too", at: 6.4, audio: 5.9...6.3, final: false),
                               .voiced(until: 6.25), .submit(at: 6.5))
        try #require(actions.contains(.send(text: "Check Rome too")))
        let taken = turn.takeSaid()
        let said = try #require(taken)
        #expect(said.pieces == [.init(text: "Check", audio: 5...5.5), .init(text: "Rome too", audio: 5.9...6.3)])
        #expect(said.endedAt == 6.25)
        #expect(said.playing == [3.1...4.7])
        #expect(said.answeringSpeechEndedAt == 4)
        let nothing = turn.takeSaid()
        #expect(nothing == nil)
    }

    @Test func takeSaidHasNoAnsweringSpeechEndForAnAdditionOverSpeech() throws {
        var turn = try speakingTurn()
        let actions = turn.run(.add(at: 4), transcript("And Rome too?", at: 5, audio: 4.1...4.9),
                               .speechFinished(id: 1, at: 5.1), .tick(at: 5.9))
        try #require(actions.contains(.sendAddition(text: "And Rome too?")))
        let taken = turn.takeSaid()
        let said = try #require(taken)
        #expect(said.pieces == [.init(text: "And Rome too?", audio: 4.1...4.9)])
        #expect(said.answeringSpeechEndedAt == nil)
    }

    @Test func takeSaidExcludesADroppedNoiseFromTheNextSend() throws {
        var turn = try speakingTurn()
        let noise = turn.run(transcript("ehm", at: 3.5, audio: 3.3...3.5), .tick(at: 4.5))
        #expect(noise == [.holdSpeaking(true), .holdSpeaking(false)])
        let nothing = turn.takeSaid()
        #expect(nothing == nil)

        _ = turn.run(reply(.end, at: 4.6), .speechFinished(id: 1, at: 4.7))
        let actions = turn.run(transcript("Check Rome too.", at: 6.5, audio: 6...6.5), .submit(at: 6.6))
        try #require(actions.contains(.send(text: "Check Rome too.")))
        let taken = turn.takeSaid()
        let said = try #require(taken)
        #expect(said.pieces == [.init(text: "Check Rome too.", audio: 6...6.5)])
    }

    @Test func outgoingMessageRoundTripsWithBothJSONCoders() throws {
        var message = OutgoingMessage(mid: "spoken", text: Self.phrase.text, voice: true)
        message.manner = SpokenManner(phrases: [Self.phrase])
        let outboxData = try SHAFTJSON.encoder().encode(message)
        #expect(try SHAFTJSON.decoder().decode(OutgoingMessage.self, from: outboxData) == message)
        let plainData = try JSONEncoder().encode(message)
        #expect(try JSONDecoder().decode(OutgoingMessage.self, from: plainData) == message)
    }

    @Test func outgoingMessageDecodesOlderStoredJSONWithoutManner() throws {
        let data = Data(#"{"mid":"old","text":"Hello","mode":"now","quotes":[],"files":[],"voice":true}"#.utf8)
        let expected = OutgoingMessage(mid: "old", text: "Hello", voice: true)
        #expect(try SHAFTJSON.decoder().decode(OutgoingMessage.self, from: data) == expected)
        #expect(try JSONDecoder().decode(OutgoingMessage.self, from: data) == expected)
    }

    private func form(_ request: StubServer.Request) throws -> ParsedMultipart {
        try ParsedMultipart(body: request.body, contentType: #require(request.header("Content-Type")))
    }

    @Test func sendIncludesSnakeCaseMannerOnlyForVoiceWithMeasurements() async throws {
        let server = StubServer { _ in .json(200, #"{"said":"Sent.","chat":"web-1","file":null}"#) }
        let client = server.client
        let manner = SpokenManner(phrases: [Self.phrase])
        var spoken = OutgoingMessage(mid: "spoken", text: Self.phrase.text, voice: true)
        spoken.manner = manner
        var typed = OutgoingMessage(mid: "typed", text: spoken.text)
        typed.manner = manner
        let unmeasured = OutgoingMessage(mid: "unmeasured", text: spoken.text, voice: true)
        for message in [spoken, typed, unmeasured] {
            _ = try await client.send("example", message)
        }

        let requests = server.requests
        try #require(requests.count == 3)
        let spokenForm = try form(requests[0])
        #expect(spokenForm.field("voice") == "1")
        #expect(spokenForm.field("text") == spoken.text)
        let wire = Data(try #require(spokenForm.field("manner")).utf8)
        let json = try #require(JSONSerialization.jsonObject(with: wire) as? [String: [[String: Any]]])
        #expect(Set(json.keys) == ["phrases"])
        let phrase = try #require(json["phrases"]?.first)
        #expect(Set(phrase.keys) == [
            "text", "pause_before_s", "ending", "ending_st", "pitch", "loudness", "pace", "stressed",
            "confidence", "reads_as", "reads_as_confidence"
        ])
        #expect(try SHAFTJSON.decoder().decode(SpokenManner.self, from: wire) == manner)

        let typedForm = try form(requests[1])
        #expect(typedForm.field("voice") == nil)
        #expect(typedForm.field("manner") == nil)
        let unmeasuredForm = try form(requests[2])
        #expect(unmeasuredForm.field("voice") == "1")
        #expect(unmeasuredForm.field("manner") == nil)
    }

    @Test(arguments: [true, false, nil] as [Bool?])
    func voicesResponseDecodesTheOptionalHearsMannerSetting(_ setting: Bool?) throws {
        let field = setting.map { ",\"hears_manner\":\($0)" } ?? ""
        let data = Data("{\"voices\":{},\"proposals\":[],\"available\":{}\(field)}".utf8)
        #expect(try SHAFTJSON.decoder().decode(VoicesResponse.self, from: data).hearsManner == setting)
    }

    @Test func disablingHearsMannerPostsFalseAndUpdatesThatInstance() async throws {
        let server = StubServer { request in
            if request.method == "GET" {
                return .json(200, #"{"voices":{},"proposals":[],"available":{},"hears_manner":true}"#)
            }
            return .json(200, #"{"voices":{},"proposals":[],"available":{},"hears_manner":false}"#)
        }
        let client = server.client
        #expect(!client.hearsManner("example"))
        _ = try await client.voices("example")
        #expect(client.hearsManner("example"))
        let updated = try await client.setHearsManner("example", on: false)
        let request = try #require(server.requests.last)
        #expect(request.method == "POST")
        #expect(request.path == "/app/v1/voices/example")
        #expect(try JSONDecoder().decode([String: Bool].self, from: request.body) == ["hears_manner": false])
        #expect(updated.hearsManner == false)
        #expect(!client.hearsManner("example"))
    }

    @Test @MainActor func watchSendForwardsTheMannerForItsInstanceAndText() async throws {
        let server = StubServer { request in
            if request.path == "/app/v1/chat/example/send" {
                return .json(200, #"{"said":"Sent.","chat":"web-1","file":null}"#)
            }
            if request.path == "/app/v1/chat/example/web-1" { return .notModified }
            throw StubServer.NetworkDown()
        }
        let manner = SpokenManner(phrases: [Self.phrase])
        var lookups: [String] = []
        var answer = WatchAnswer()
        _ = await WatchDesk.handle(.send(instance: "example", text: Self.phrase.text, mid: "watch-spoken"),
                                   client: server.client, language: { _ in .en }, manner: { instance, text in
            lookups.append(instance)
            lookups.append(text)
            return manner
        }, answer: { answer = $0 })

        #expect(lookups == ["example", Self.phrase.text])
        #expect(answer == WatchAnswer(said: "Sent.", chat: "web-1"))
        let request = try #require(server.requests.first { $0.path == "/app/v1/chat/example/send" })
        let sent = try form(request)
        #expect(sent.field("text") == Self.phrase.text)
        #expect(sent.field("voice") == "1")
        let wire = Data(try #require(sent.field("manner")).utf8)
        #expect(try SHAFTJSON.decoder().decode(SpokenManner.self, from: wire) == manner)
    }
}
