import AVFoundation
import Foundation
import Testing
@testable import SHAFTKit

@MainActor
private final class FakeReadAloudSynth: ReadAloudSynth {
    var batches: [[String]] = []
    var voices: [AVSpeechSynthesisVoice?] = []
    var progress: [@MainActor () -> Void] = []
    var completions: [@MainActor () -> Void] = []
    var clips: [Data] = []
    var clipProgress: [@MainActor (TimeInterval) -> Void] = []
    var clipCompletions: [@MainActor (Bool) -> Void] = []
    var stops = 0
    var speed: Double = 1

    func speak(_ utterances: [String], voice: AVSpeechSynthesisVoice?,
               onProgress: @escaping @MainActor () -> Void,
               onFinish: @escaping @MainActor () -> Void) {
        batches.append(utterances)
        voices.append(voice)
        progress.append(onProgress)
        completions.append(onFinish)
    }

    var servers: [ServerSpeech] = []

    func speak(_ utterances: [String], server: ServerSpeech, voice: AVSpeechSynthesisVoice?,
               onProgress: @escaping @MainActor () -> Void,
               onFinish: @escaping @MainActor () -> Void) {
        servers.append(server)
        speak(utterances, voice: voice, onProgress: onProgress, onFinish: onFinish)
    }

    func play(_ audio: Data, onProgress: @escaping @MainActor (TimeInterval) -> Void,
              onFinish: @escaping @MainActor (Bool) -> Void) {
        clips.append(audio)
        clipProgress.append(onProgress)
        clipCompletions.append(onFinish)
    }

    /// The latest batch speaks a word.
    func speakAWord() { progress.last?() }

    func stop() { stops += 1 }
}

@Suite struct ReadAloudLanguageTests {
    @Test func detectsEnglishAndItalianParagraphs() {
        #expect(ReadAloudLanguage.detect("The morning sunlight filled the kitchen. I opened the window and watched the birds in the garden.") == .en)
        #expect(ReadAloudLanguage.detect("La luce del mattino illuminava la cucina. Ho aperto la finestra e guardato gli uccelli nel giardino.") == .it)
    }

    @Test func emptyAndWhitespaceHaveNoLanguage() {
        #expect(ReadAloudLanguage.detect("") == nil)
        #expect(ReadAloudLanguage.detect(" \n\t ") == nil)
    }
}

@MainActor
private final class WatchdogWait {
    private(set) var durations: [TimeInterval] = []
    private var gates: [AsyncStream<Void>.Continuation] = []
    private var completed: Set<Int> = []
    private(set) var cancelled: Set<Int> = []

    func wait(_ duration: TimeInterval) async throws {
        let index = durations.count
        let (events, gate) = AsyncStream<Void>.makeStream()
        durations.append(duration)
        gates.append(gate)
        defer { completed.insert(index) }
        for await _ in events {}
        if Task.isCancelled { cancelled.insert(index) }
        try Task.checkCancellation()
    }

    func armed(_ index: Int, for duration: TimeInterval) async throws {
        try #require(await eventually { self.durations.count > index })
        #expect(durations[index] == duration)
    }

    func expire(_ index: Int) async throws {
        gates[index].finish()
        // The watchdog handles the wait's result on the same actor without another suspension.
        try #require(await eventually { self.completed.contains(index) })
    }
}

@Suite @MainActor struct ReadAloudPlayerTests {
    @Test func speechThatNeverStartsClearsPlayingAfterTheStallTimeout_20261114() async throws {
        let synth = FakeReadAloudSynth()
        let clock = WatchdogWait()
        let player = ReadAloudPlayer(synth: synth, stallTimeout: 0.05, wait: clock.wait)
        defer { player.stop() }
        player.toggle(id: "a", markdown: "First message.", voiceIdentifier: nil, language: .en)
        #expect(player.playing == "a")
        let before = synth.stops
        try await clock.armed(0, for: 0.05)
        try await clock.expire(0)
        #expect(player.playing == nil)
        #expect(synth.stops == before + 1)
    }

    /// The iPhone simulator, 2026-11-14: the synthesizer said it started, its audio queue failed, and it never said it
    /// finished. The ■ stayed for good although nothing was heard.
    @Test func speechThatStartsThenGoesSilentClearsPlaying_20261114() async throws {
        let synth = FakeReadAloudSynth()
        let clock = WatchdogWait()
        let player = ReadAloudPlayer(synth: synth, stallTimeout: 0.05, wait: clock.wait)
        defer { player.stop() }
        player.toggle(id: "a", markdown: "First message.", voiceIdentifier: nil, language: .en)
        #expect(player.playing == "a")
        let before = synth.stops
        try await clock.armed(0, for: 0.05)
        synth.speakAWord()
        try await clock.armed(1, for: 0.05)
        try await clock.expire(0)
        #expect(clock.cancelled.contains(0))
        #expect(player.playing == "a")
        try await clock.expire(1)
        #expect(player.playing == nil, "no word for longer than the stall timeout: the reading is over")
        #expect(synth.stops == before + 1)
    }

    @Test func speechThatKeepsSpeakingIsNotStoppedByTheWatchdog() async throws {
        let synth = FakeReadAloudSynth()
        let clock = WatchdogWait()
        let player = ReadAloudPlayer(synth: synth, stallTimeout: 0.1, wait: clock.wait)
        defer { player.stop() }
        player.toggle(id: "a", markdown: "First message.", voiceIdentifier: nil, language: .en)
        let before = synth.stops
        try await clock.armed(0, for: 0.1)
        for index in 0..<10 {
            synth.speakAWord()
            try await clock.armed(index + 1, for: 0.1)
            try await clock.expire(index)
            #expect(clock.cancelled.contains(index))
            #expect(player.playing == "a")
            #expect(synth.stops == before)
        }
    }

    @Test func staleWatchdogDoesNotStopANewerMessage() async throws {
        let synth = FakeReadAloudSynth()
        let clock = WatchdogWait()
        let player = ReadAloudPlayer(synth: synth, stallTimeout: 0.1, wait: clock.wait)
        defer { player.stop() }
        player.toggle(id: "a", markdown: "First message.", voiceIdentifier: nil, language: .en)
        try await clock.armed(0, for: 0.1)
        player.toggle(id: "b", markdown: "Second message.", voiceIdentifier: nil, language: .en)
        let before = synth.stops
        try await clock.armed(1, for: 0.1)
        synth.speakAWord()
        try await clock.armed(2, for: 0.1)
        try await clock.expire(0)
        #expect(clock.cancelled.contains(0))
        #expect(player.playing == "b")
        #expect(synth.stops == before)
    }

    @Test func aWordFromAnEarlierReadingDoesNotKeepANewerOneAlive() async throws {
        let synth = FakeReadAloudSynth()
        let clock = WatchdogWait()
        let player = ReadAloudPlayer(synth: synth, stallTimeout: 0.1, wait: clock.wait)
        defer { player.stop() }
        player.toggle(id: "a", markdown: "First message.", voiceIdentifier: nil, language: .en)
        try await clock.armed(0, for: 0.1)
        synth.speakAWord()
        try await clock.armed(1, for: 0.1)
        let first = try #require(synth.progress.last)
        player.toggle(id: "b", markdown: "Second message.", voiceIdentifier: nil, language: .en)
        try await clock.armed(2, for: 0.1)
        synth.speakAWord()
        try await clock.armed(3, for: 0.1)
        first()                                // a late word of the reading that was replaced
        try await clock.expire(3)
        #expect(!clock.cancelled.contains(3))
        #expect(clock.durations.count == 4)
        #expect(player.playing == nil, "b spoke nothing: it stalled, whatever a said")
    }

    @Test func speaksChunkerSentencesWithoutMarkupOrCodeContents() {
        let synth = FakeReadAloudSynth()
        let player = ReadAloudPlayer(synth: synth)
        let markdown = "This is **bold**. Read the next sentence.\n\n```swift\nlet secret = 42\n```\n\n| A | B |\n|---|---|\n| 1 | 2 |\n"
        var chunker = SpeechChunker(language: .en)
        let expected = chunker.feed(markdown) + chunker.finish()
        #expect(expected == ["This is bold.", "Read the next sentence.", "There's some code in the chat.", "There's a table in the chat."])
        player.toggle(id: "example/a1", markdown: markdown, voiceIdentifier: nil, language: .en)
        #expect(synth.batches == [expected])
        #expect(player.playing == "example/a1")
    }

    @Test(arguments: ["[voice]", "[voce]", "[done]", "[fatto]", "[note]", "[nota]", "**[VoIcE]**", "[FaTtO]"])
    func savedAnswerHidesDeliveryTag_451(tag: String) {
        let synth = FakeReadAloudSynth()
        let player = ReadAloudPlayer(synth: synth)
        player.toggle(id: "a", markdown: tag + " \nFirst words stay.", voiceIdentifier: nil, language: .en)
        #expect(synth.batches == [["First words stay."]])
    }

    @Test func savedAnswerKeepsALeadingLinkAndOrdinaryWords_451() {
        let synth = FakeReadAloudSynth()
        let player = ReadAloudPlayer(synth: synth)
        player.toggle(id: "a", markdown: "[voice](https://example.com) control works.", voiceIdentifier: nil, language: .en)
        player.toggle(id: "b", markdown: "Voice control works.", voiceIdentifier: nil, language: .en)
        player.toggle(id: "c", markdown: "[done]", voiceIdentifier: nil, language: .en)
        #expect(synth.batches == [["voice control works."], ["Voice control works."]])
        #expect(player.playing == nil)
    }

    @Test(.enabled(if: !AVSpeechSynthesisVoice.speechVoices().isEmpty, "No speech voices are installed on this device."))
    func installedIdentifierIsUsed() throws {
        let installed = try #require(AVSpeechSynthesisVoice.speechVoices().first)
        let synth = FakeReadAloudSynth()
        let player = ReadAloudPlayer(synth: synth)
        player.toggle(id: "a", markdown: "The message is ready to read.", voiceIdentifier: installed.identifier, language: .en)
        #expect(synth.voices.count == 1)
        #expect(synth.voices[0]?.identifier == installed.identifier)
    }

    /// The bug (2026-11-27): ▶ read a message in the voice of the language the text was detected in, so an Italian
    /// reply to an instance whose voice mode speaks English (or the reverse) came out in another voice than voice mode's.
    /// Voice mode's language wins over the text's: a missing or nil identifier falls back to that language's system
    /// voice, never to the detected one's.
    @Test(.enabled(if: AVSpeechSynthesisVoice(language: VoiceLanguage.en.bcp47) != nil
                       && AVSpeechSynthesisVoice(language: VoiceLanguage.it.bcp47) != nil,
                   "English and Italian system speech voices are needed on this device."))
    func voiceModeLanguageWinsOverTheTextsLanguage_20261127() {
        let english = AVSpeechSynthesisVoice(language: VoiceLanguage.en.bcp47)?.identifier
        #expect(english != AVSpeechSynthesisVoice(language: VoiceLanguage.it.bcp47)?.identifier)
        let identifiers: [String?] = ["example.voice.does-not-exist", nil]
        for identifier in identifiers {
            let synth = FakeReadAloudSynth()
            let player = ReadAloudPlayer(synth: synth)
            player.toggle(id: "a", markdown: "La luce del mattino illuminava la cucina. Ho aperto la finestra per guardare il giardino.",
                          voiceIdentifier: identifier, language: .en)
            #expect(synth.voices.count == 1)
            #expect(synth.voices[0]?.identifier == english)
        }
    }

    @Test func sameIDStopsAndDoesNotSpeakAgain() {
        let synth = FakeReadAloudSynth()
        let player = ReadAloudPlayer(synth: synth)
        player.toggle(id: "a", markdown: "Hello there.", voiceIdentifier: nil, language: .en)
        let before = synth.stops
        player.toggle(id: "a", markdown: "Hello there.", voiceIdentifier: nil, language: .en)
        #expect(synth.stops == before + 1)
        #expect(synth.batches == [["Hello there."]])
        #expect(player.playing == nil)
    }

    @Test func anotherIDStopsFirstAndStaleFinishCannotClearSecond() {
        let synth = FakeReadAloudSynth()
        let player = ReadAloudPlayer(synth: synth)
        player.toggle(id: "a", markdown: "First message.", voiceIdentifier: nil, language: .en)
        let before = synth.stops
        player.toggle(id: "b", markdown: "Second message.", voiceIdentifier: nil, language: .en)
        #expect(synth.stops == before + 1)
        #expect(synth.batches == [["First message."], ["Second message."]])
        synth.completions[0]()
        #expect(player.playing == "b")
        synth.completions[1]()
        #expect(player.playing == nil)
    }

    @Test func explicitStopClearsPlayingAndInvalidatesFinish() {
        let synth = FakeReadAloudSynth()
        let player = ReadAloudPlayer(synth: synth)
        player.toggle(id: "a", markdown: "Hello there.", voiceIdentifier: nil, language: .en)
        player.stop()
        #expect(player.playing == nil)
        synth.completions[0]()
        #expect(player.playing == nil)
    }

    @Test func unspokenMarkupDoesNotStartPlayback() {
        let synth = FakeReadAloudSynth()
        let player = ReadAloudPlayer(synth: synth)
        player.toggle(id: "a", markdown: "---\n\n", voiceIdentifier: nil, language: .it)
        #expect(synth.batches.isEmpty)
        #expect(player.playing == nil)
    }

    // On iPhone (2026-12-11), speaker clips were muted with the silent switch on. They now use read-aloud playback.
    @Test func speakerClipUsesReadAloudAndClearsOnFinish_20261211() {
        let synth = FakeReadAloudSynth()
        let player = ReadAloudPlayer(synth: synth)
        let audio = Data([1, 2])
        player.toggle(id: "clip/a", audio: audio, onFailure: { Issue.record("The clip finished normally.") })
        #expect(synth.clips == [audio])
        #expect(player.playing == "clip/a")
        synth.clipCompletions[0](true)
        #expect(player.playing == nil)
    }

    @Test func tappingSameSpeakerClipStopsWithoutReportingFailure_20261211() {
        let synth = FakeReadAloudSynth()
        let player = ReadAloudPlayer(synth: synth)
        player.toggle(id: "clip/a", audio: Data(), onFailure: { Issue.record("The clip was stopped.") })
        let before = synth.stops
        player.toggle(id: "clip/a", audio: Data())
        #expect(player.playing == nil)
        #expect(synth.stops == before + 1)
        #expect(synth.clips.count == 1)
        synth.clipCompletions[0](false)  // A callback already queued before the stop.
    }

    @Test func tenSecondSpeakerClipOutlastsSpeechStallTimeout_20261211() async throws {
        let synth = FakeReadAloudSynth()
        let clock = WatchdogWait()
        let player = ReadAloudPlayer(synth: synth, stallTimeout: 0.05, wait: clock.wait)
        defer { player.stop() }
        player.toggle(id: "clip/a", audio: Data(), onFailure: { Issue.record("The clip is still playing.") })
        let before = synth.stops
        try await clock.armed(0, for: 0.05)
        synth.clipProgress[0](10)
        try await clock.armed(1, for: 10.05)
        try await clock.expire(0)
        #expect(clock.cancelled.contains(0))
        #expect(player.playing == "clip/a")
        #expect(synth.stops == before)
        synth.clipCompletions[0](true)
        #expect(player.playing == nil)
        try await clock.expire(1)
        #expect(clock.cancelled.contains(1))
        #expect(synth.stops == before)
    }

    @Test func speakerClipFailureIsReportedAndClearsPlaying_20261211() {
        let synth = FakeReadAloudSynth()
        let player = ReadAloudPlayer(synth: synth)
        var failures = 0
        player.toggle(id: "clip/a", audio: Data(), onFailure: { failures += 1 })
        synth.clipCompletions[0](false)
        #expect(player.playing == nil)
        #expect(failures == 1)
    }

    @Test func replacedSpeakerClipCannotClearNewPlayback_20261211() {
        let synth = FakeReadAloudSynth()
        let player = ReadAloudPlayer(synth: synth)
        player.toggle(id: "clip/a", audio: Data(), onFailure: { Issue.record("The clip was replaced.") })
        player.toggle(id: "clip/b", audio: Data())
        synth.clipCompletions[0](true)
        #expect(player.playing == "clip/b")
        synth.clipCompletions[1](true)
        #expect(player.playing == nil)
    }
}
