import AVFoundation
import Foundation
import Testing
@testable import SHAFTKit

struct VoiceMannerTests {
    private struct Tone {
        var range: ClosedRange<Double>
        var hz = 160.0
        var endHz: Double?
        var amplitude = 0.18

        /// Integrate the glide so its pitch and envelope are independent of buffer boundaries.
        func sample(at time: Double) -> Double {
            let age = time - range.lowerBound
            let length = range.upperBound - range.lowerBound
            let glideS = min(length, 0.38)
            let glideAge = max(0, age - (length - glideS))
            let cycles = hz * age + ((endHz ?? hz) - hz) * glideAge * glideAge / (2 * glideS)
            let phase = 2 * Double.pi * cycles
            let envelope = min(1, age / 0.018, (length - age) / 0.018)
            return amplitude * envelope * (sin(phase) + 0.27 * sin(2 * phase) + 0.12 * sin(3 * phase))
        }
    }

    /// The second channel is silent, so interleaved tests also exercise the channel stride.
    private func buffer(rate: Double, common: AVAudioCommonFormat, channels: AVAudioChannelCount,
                        capacity: Int) throws -> AVAudioPCMBuffer {
        let format = try #require(AVAudioFormat(commonFormat: common, sampleRate: rate,
                                                channels: channels, interleaved: true))
        return try #require(AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(capacity)))
    }

    private func feed(_ tracker: inout MannerTracker, from: Double = 0, to: Double, tones: [Tone],
                      noise: Double = 0.004, rate: Double = 8_000, chunk: Int = 509,
                      common: AVAudioCommonFormat = .pcmFormatFloat32, channels: AVAudioChannelCount = 1) throws {
        let pcm = try buffer(rate: rate, common: common, channels: channels, capacity: chunk)
        let total = Int(((to - from) * rate).rounded())
        var seed: UInt64 = 14
        var toneIndex = 0
        for offset in stride(from: 0, to: total, by: chunk) {
            let count = min(chunk, total - offset)
            pcm.frameLength = AVAudioFrameCount(count)
            for index in 0..<count {
                let time = from + Double(offset + index) / rate
                while toneIndex < tones.count, tones[toneIndex].range.upperBound < time { toneIndex += 1 }
                let tone = toneIndex < tones.count && tones[toneIndex].range.contains(time) ?
                    tones[toneIndex].sample(at: time) : 0
                seed = seed &* 6_364_136_223_846_793_005 &+ 1
                let background = (Double(seed >> 40) / Double(1 << 23) - 1) * noise
                let value = tone + background
                let sample = index * pcm.stride
                if let data = pcm.floatChannelData?[0] {
                    data[sample] = Float(value)
                    if channels > 1 { data[sample + 1] = 0 }
                } else if let data = pcm.int16ChannelData?[0] {
                    data[sample] = Int16((value * 32767).rounded())
                    if channels > 1 { data[sample + 1] = 0 }
                }
            }
            tracker.hear(pcm, endingAt: from + Double(offset + count) / rate)
        }
    }

    private let words: [TranscriptEvent.Word] = [
        .init(text: "Take", said: 0.3...0.55),
        .init(text: " that", said: 0.55...0.79),
        .init(text: " road", said: 0.79...1.4)
    ]

    @Test(arguments: [100.0, 160.0, 265.0])
    func sameWordsDifferentEndings(_ hz: Double) throws {
        var tracker = MannerTracker()
        try feed(&tracker, to: 1.6, tones: [Tone(range: 0.3...1.4, endHz: hz)])
        let summary1 = tracker.summary(words: words, text: "Take that road", from: 0.3, to: 1.4)
        let summary = try #require(summary1)
        let phrase = try #require(summary.phrases.first)
        #expect(phrase.text == "Take that road")
        #expect(phrase.confidence == .high)
        if hz < 160 {
            #expect(phrase.ending == .falling)
            #expect((phrase.endingSt ?? 0) <= -2.5)
            #expect(phrase.readsAs == nil)
        } else if hz > 160 {
            #expect(phrase.ending == .rising)
            #expect((phrase.endingSt ?? 0) >= 5)
            #expect(phrase.readsAs == .question)
            #expect(phrase.readsAsConfidence == .medium)
        } else {
            #expect(phrase.ending == .level)
            #expect(abs(phrase.endingSt ?? .infinity) <= 0.1)
            #expect(phrase.readsAs == nil)
        }
    }

    @Test func aHalfFrequencyTailDoesNotTurnLevelSpeechIntoAFall() throws {
        var tracker = MannerTracker()
        try feed(&tracker, to: 1.6, tones: [
            Tone(range: 0.3...1.31, hz: 190), Tone(range: 1.31...1.4, hz: 95)
        ])
        let summary2 = tracker.summary(words: words, text: "", from: 0.3, to: 1.4)
        let result = try #require(summary2)
        #expect(result.phrases.first?.ending == .level)
    }

    @Test(arguments: [0, 1])
    func stressFollowsTheProminentWord(_ prominent: Int) throws {
        let text = ["Mark,", " this", " page."]
        var words: [TranscriptEvent.Word] = []
        var tones: [Tone] = []
        var at = 0.3
        for index in text.indices {
            let stress = index == prominent
            let end = at + (stress ? 0.46 : 0.20)
            words.append(.init(text: text[index], said: at...end))
            tones.append(Tone(range: at...end, hz: stress ? 235 : 165 - Double(index) * 4,
                              amplitude: stress ? 0.30 : 0.10))
            at = end + 0.045
        }
        var tracker = MannerTracker()
        try feed(&tracker, to: at + 0.2, tones: tones)
        let summary3 = tracker.summary(words: words, text: "Mark, this page.", from: 0.3, to: at)
        let result = try #require(summary3)
        #expect(result.phrases.first?.stressed == [prominent == 0 ? "Mark" : "this"])
    }

    @Test func punctuationSeparatesDifferentContours() throws {
        let words: [TranscriptEvent.Word] = [
            .init(text: " Wait", said: 0.3...0.65),
            .init(text: " here.", said: 0.65...1.25),
            .init(text: " Go", said: 1.33...1.66),
            .init(text: " there?", said: 1.66...2.36)
        ]
        var tracker = MannerTracker()
        try feed(&tracker, to: 2.5, tones: [
            Tone(range: 0.3...1.25, endHz: 98), Tone(range: 1.33...2.36, endHz: 270)
        ])
        let summary4 = tracker.summary(words: words, text: "", from: 0.3, to: 2.36)
        let result = try #require(summary4)
        #expect(result.phrases.map(\.text) == ["Wait here.", "Go there?"])
        #expect(result.phrases.map(\.ending) == [.falling, .rising])
        #expect(result.phrases.allSatisfy { $0.pauseBeforeS == nil && $0.readsAs == nil })
    }

    @Test func aTimedPauseNeedsSilenceAndUntimedTextStaysWhole() throws {
        let words: [TranscriptEvent.Word] = [
            .init(text: " First", said: 1...1.7), .init(text: " second ", said: 2.45...3.2)
        ]
        let text = " First second "
        let tones = [Tone(range: 1...1.7, endHz: 100), Tone(range: 2.45...3.2, endHz: 265)]
        var tracker = MannerTracker()
        try feed(&tracker, to: 3.4, tones: tones)
        let summary5 = tracker.summary(words: words, text: text, from: 1, to: 3.2, previousSpeechEndedAt: 0.2)
        let timed = try #require(summary5)
        #expect(timed.phrases.map(\.text) == ["First", "second"])
        #expect(timed.phrases.map(\.pauseBeforeS) == [0.8, 0.8])
        let summary6 = tracker.summary(words: [], text: text, from: 1, to: 3.2)
        let untimed = try #require(summary6)
        #expect(untimed.phrases.count == 1)
        #expect(untimed.phrases.first?.text == text)
        #expect(untimed.phrases.first?.stressed == nil)
        #expect(untimed.phrases.first?.pauseBeforeS == nil)

        tracker.reset()
        try feed(&tracker, to: 3.4, tones: [Tone(range: 1...3.2)])
        let summary7 = tracker.summary(words: words, text: text, from: 1, to: 3.2)
        let voicedGap = try #require(summary7)
        #expect(voicedGap.phrases.count == 1)
        #expect(voicedGap.phrases.first?.pauseBeforeS == nil)
    }

    @Test(arguments: [false, true])
    func noiseAndSpeechBuriedInNoiseAbstain(_ withSpeech: Bool) throws {
        var tracker = MannerTracker()
        let tones = withSpeech ? [Tone(range: 0.5...1.4, endHz: 240, amplitude: 0.06)] : []
        try feed(&tracker, to: 1.6, tones: tones, noise: 0.28)
        let summary8 = tracker.summary(words: [], text: "hello", from: 0.5, to: 1.4)
        #expect(summary8 == nil)
    }

    @Test func playbackNeitherProducesAPhraseNorTrainsTheBaseline() throws {
        var tracker = MannerTracker()
        try feed(&tracker, to: 7.3, tones: [Tone(range: 0.3...7.1, hz: 260, amplitude: 0.35)])
        let summary9 = tracker.summary(words: [], text: "playback", from: 0.3, to: 7.1, excluding: [0.2...7.2])
        #expect(summary9 == nil)
        try feed(&tracker, from: 7.3, to: 8.6, tones: [Tone(range: 7.5...8.4)])
        let summary10 = tracker.summary(words: [], text: "live", from: 7.5, to: 8.4)
        let clean = try #require(summary10)
        #expect(clean.phrases.first?.ending == .level)
        #expect(clean.phrases.first?.pitch == nil)
        #expect(clean.phrases.first?.loudness == nil)
        #expect(clean.phrases.first?.pace == nil)
    }

    @Test func playbackOverlapIsMeasuredAgainstVoicing() throws {
        var tracker = MannerTracker()
        try feed(&tracker, to: 2, tones: [Tone(range: 0.5...1.5)])
        let summary11 = tracker.summary(words: [], text: "voice", from: 0, to: 2, excluding: [0.8...0.93])
        #expect(summary11 == nil)
        let clean = tracker.summary(words: [], text: "voice", from: 0, to: 2, excluding: [0.8...0.85])
        #expect(clean?.phrases.first?.ending == .level)
    }

    @Test func aTurnComparesWithTheSpeakersEarlierTurns() throws {
        var tracker = MannerTracker()
        try feed(&tracker, to: 7.5, tones: [Tone(range: 0.3...7.3, amplitude: 0.09)])
        let summary12 = tracker.summary(words: [], text: "one two three four five six seven", from: 0.3, to: 7.3)
        let baseline = try #require(summary12)
        #expect(baseline.phrases.first?.pitch == nil)
        #expect(baseline.phrases.first?.loudness == nil)
        #expect(baseline.phrases.first?.pace == nil)
        // Too early to compare is said, not left to read as "as usual".
        #expect(baseline.turn == nil)
        #expect(baseline.notCompared == .init(pitch: .learning, loudness: .learning, pace: .learning, pauses: .learning))

        try feed(&tracker, from: 7.5, to: 9, tones: [Tone(range: 7.7...8.85, hz: 230, amplitude: 0.22)])
        let summary13 = tracker.summary(words: [], text: "one two three four", from: 7.7, to: 8.85)
        let changed = try #require(summary13)
        // One phrase is the whole turn: the difference is said once, of the turn.
        #expect(changed.turn?.pitch == .higher)
        #expect(abs((changed.turn?.pitchSt ?? 0) - 6.3) < 0.5)
        #expect(changed.turn?.loudness == .louder)
        #expect(abs((changed.turn?.loudnessDb ?? 0) - 7.8) < 1.5)
        #expect(changed.turn?.pace == .faster)
        #expect(changed.phrases.allSatisfy { $0.pitch == nil && $0.loudness == nil && $0.pace == nil })
        #expect(changed.notCompared == .init(pauses: .learning))

        tracker.reset()
        try feed(&tracker, from: 9, to: 10.5, tones: [Tone(range: 9.2...10.3, hz: 230, amplitude: 0.22)])
        let summary14 = tracker.summary(words: [], text: "one two three four", from: 9.2, to: 10.3)
        let reset = try #require(summary14)
        #expect(reset.phrases.first?.pitch == nil)
        #expect(reset.phrases.first?.loudness == nil)
        #expect(reset.phrases.first?.pace == nil)
        // Too early to compare is said, not left to read as "as usual".
        #expect(reset.turn == nil)
        #expect(reset.notCompared == .init(pitch: .learning, loudness: .learning, pace: .learning, pauses: .learning))
    }

    // MARK: - Against the speaker's usual voice (issue 504)

    private struct Said {
        var words: [TranscriptEvent.Word] = []
        var tones: [Tone] = []
        var end = 0.0
    }

    /// Words said one after the other from `start`, each of `wordS`, with a pause of `pauses[index]` before it.
    private func said(_ texts: [String], from start: Double, wordS: Double = 0.4, pauses: [Int: Double] = [:],
                      hz: Double = 160, amplitude: Double = 0.12, loud: Set<Int> = [], higher: Set<Int> = []) -> Said {
        var result = Said(end: start)
        for (index, text) in texts.enumerated() {
            let from = result.end + (pauses[index] ?? 0), to = from + wordS
            result.words.append(.init(text: " " + text, said: from...to))
            // A dip between words, too short to be a pause.
            result.tones.append(Tone(range: (from + 0.01)...(to - 0.01), hz: higher.contains(index) ? hz * 1.4 : hz,
                                     amplitude: loud.contains(index) ? amplitude * 2.5 : amplitude))
            result.end = to
        }
        return result
    }

    private static let usualWords = (0..<24).map { _ in "parole" }

    /// Someone who has spoken for some seconds, pausing `pause` after every third word.
    private func acquainted(pause: Double, wordS: Double = 0.4, input: String? = nil) throws -> (MannerTracker, Double) {
        let pauses = Dictionary(uniqueKeysWithValues: stride(from: 3, to: Self.usualWords.count, by: 3).map { ($0, pause) })
        let usual = said(Self.usualWords, from: 0.3, wordS: wordS, pauses: pauses)
        var tracker = MannerTracker()
        if let input { tracker.hears(through: input, at: 0) }
        try feed(&tracker, to: usual.end + 0.3, tones: usual.tones)
        _ = tracker.summary(words: usual.words, text: "", from: 0.3, to: usual.end)
        return (tracker, usual.end + 0.3)
    }

    private func turn(_ said: Said, after start: Double, in tracker: inout MannerTracker) throws -> SpokenManner? {
        try feed(&tracker, from: start, to: said.end + 0.3, tones: said.tones)
        return tracker.summary(words: said.words, text: "", from: said.words[0].said.lowerBound, to: said.end)
    }

    @Test func theSamePauseMeansMoreFromSomeoneWhoHardlyPauses() throws {
        var results: [Double: SpokenManner.Phrase?] = [:]
        for usual in [0.2, 0.6] {
            var (tracker, now) = try acquainted(pause: usual)
            let said = said(["ci", "vediamo", "forse", "domani", "mattina"], from: now + 0.2, pauses: [3: 0.6])
            let manner = try #require(try turn(said, after: now, in: &tracker))
            #expect(manner.notCompared?.pauses == nil)
            results[usual] = manner.phrases.first { $0.text.hasPrefix("domani") }
        }
        let brisk = try #require(results[0.2] ?? nil)
        #expect(brisk.pauseBeforeS == 0.6)
        #expect(brisk.pauseUsualS == 0.2)
        let slow = try #require(results[0.6] ?? nil)
        #expect(slow.pauseBeforeS == nil)
        #expect(slow.pauseUsualS == nil)

        // Nobody known yet: the pause, and that there is nothing to set it against.
        var tracker = MannerTracker()
        let first = said(["ci", "vediamo", "forse", "domani", "mattina"], from: 0.3, pauses: [3: 0.6])
        let manner = try #require(try turn(first, after: 0, in: &tracker))
        #expect(manner.phrases.last?.pauseBeforeS == 0.6)
        #expect(manner.phrases.last?.pauseUsualS == nil)
        #expect(manner.notCompared?.pauses == .learning)
    }

    @Test func pausesAreNotCountedAsSlowSpeech() throws {
        var (tracker, now) = try acquainted(pause: 0.2)
        let said = said((0..<9).map { _ in "parole" }, from: now + 0.2, pauses: [3: 0.45, 6: 0.45])
        let manner = try #require(try turn(said, after: now, in: &tracker))
        #expect(manner.turn?.pace == nil)
        #expect(manner.phrases.allSatisfy { $0.pace == nil })
    }

    @Test func aSlowTurnIsSaidOnceAndOneLoudPhraseIsItsOwn() throws {
        var (tracker, now) = try acquainted(pause: 0.2)
        let slow = said((0..<9).map { _ in "parole" }, from: now + 0.2, wordS: 0.52, pauses: [3: 0.6, 6: 0.6])
        let whole = try #require(try turn(slow, after: now, in: &tracker))
        #expect(whole.turn?.pace == .slower)
        #expect(abs((whole.turn?.pacePct ?? 0) + 23) <= 3)
        #expect(whole.phrases.count == 3)
        #expect(whole.phrases.allSatisfy { $0.pace == nil })

        now = slow.end + 0.3
        let one = said((0..<9).map { _ in "parole" }, from: now + 0.2, pauses: [3: 0.6, 6: 0.6], loud: [3, 4, 5])
        let local = try #require(try turn(one, after: now, in: &tracker))
        #expect(local.turn?.loudness == nil)
        #expect(local.phrases.map(\.loudness) == [nil, .louder, nil])
        #expect(abs((local.phrases[1].loudnessDb ?? 0) - 8) <= 1.5)
    }

    @Test func anotherMicrophoneOrLevelStopsOnlyTheComparisonOfLoudness() throws {
        var (tracker, now) = try acquainted(pause: 0.2, input: "built-in 10")
        tracker.hears(through: "built-in 10", at: now)
        // The change is noticed a while after the turn began: what was heard since the last look may be of either.
        let changed = said(["ci", "vediamo", "forse", "domani", "mattina"], from: now + 0.2, amplitude: 0.35)
        try feed(&tracker, from: now, to: changed.end + 0.3, tones: changed.tones)
        tracker.hears(through: "headset 10", at: changed.end)
        let measured = tracker.summary(words: changed.words, text: "", from: now + 0.2, to: changed.end)
        let manner = try #require(measured)
        #expect(manner.turn?.loudness == nil)
        #expect(manner.notCompared == .init(loudness: .inputChanged))

        // Back on the first one, its usual level is still known.
        now = changed.end + 0.3
        tracker.hears(through: "headset 10", at: now)
        tracker.hears(through: "built-in 10", at: now + 0.05)
        let back = said(["ci", "vediamo", "forse", "domani", "mattina"], from: now + 0.2, amplitude: 0.35)
        let again = try #require(try turn(back, after: now, in: &tracker))
        #expect(again.turn?.loudness == .louder)
        #expect(again.notCompared == nil)
    }

    /// "OK?" alone: that it rose is said, and that it was too short to set against the usual voice.
    @Test func aBareQuestionRisesAndIsNotCompared() throws {
        var (tracker, now) = try acquainted(pause: 0.2)
        try feed(&tracker, from: now, to: now + 1, tones: [Tone(range: (now + 0.2)...(now + 0.65), endHz: 270)])
        now += 0.2
        let measured = tracker.summary(words: [.init(text: "OK", said: now...(now + 0.45))], text: "OK", from: now, to: now + 0.45)
        let manner = try #require(measured)
        #expect(manner.phrases.first?.ending == .rising)
        #expect(manner.phrases.first?.readsAs == .question)
        #expect(manner.turn == nil)
        #expect(manner.notCompared == .init(pitch: .unmeasured, loudness: .unmeasured, pace: .unmeasured))
    }

    /// Two phrases each too short to compare do not add up to a difference of the whole message.
    @Test func phrasesTooShortToCompareSayNothingOfTheWhole() throws {
        var (tracker, now) = try acquainted(pause: 0.2)
        let short = said(["ma", "dai", "va", "bene"], from: now + 0.2, wordS: 0.24, pauses: [2: 0.6],
                         amplitude: 0.35, higher: [0, 1, 2, 3])
        let manner = try #require(try turn(short, after: now, in: &tracker))
        #expect(manner.turn == nil)
        #expect(manner.notCompared == .init(pitch: .unmeasured, loudness: .unmeasured, pace: .unmeasured))

        // One short phrase beside a long one does not keep the long one from speaking for the message.
        now = short.end + 0.3
        let mostly = said(["parole", "parole", "parole", "parole", "bene"], from: now + 0.2, pauses: [4: 0.6], amplitude: 0.35)
        let long = try #require(try turn(mostly, after: now, in: &tracker))
        #expect(long.turn?.loudness == .louder)
        #expect(long.notCompared == nil)
    }

    /// An ending corrected by octaves can climb past what the server takes, which would cost the whole note.
    @Test func aPitchChangeStaysWithinWhatTheServerTakes() {
        #expect(MannerTracker.semitones(44.214) == 36)
        #expect(MannerTracker.semitones(-44.214) == -36)
        #expect(MannerTracker.semitones(5.04) == 5)
    }

    /// The server refuses a note with a number out of its range (supervisor/manner.py), so none may leave with one.
    @Test func aVeryLongPauseStaysWithinWhatTheServerTakes() throws {
        var tracker = MannerTracker()
        let said = said(["bene", "allora", "quindi", "vengo", "anche", "domani"], from: 0.3, pauses: [3: 75])
        let manner = try #require(try turn(said, after: 0, in: &tracker))
        #expect(manner.phrases.last?.pauseBeforeS == 60)
    }

    /// On this Mac's own microphone, if it has one: asked twice it is the same, or loudness would never be compared.
    @Test func theMicrophoneInUseIsNamedTheSameEachTime() {
        let input = MicrophoneInput.current()
        #expect(MicrophoneInput.current() == input)
        #expect(input?.isEmpty != true)
        #expect(MicrophoneInput.level(0.701) == MicrophoneInput.level(0.699))
        #expect(MicrophoneInput.level(0.7) != MicrophoneInput.level(0.8))
    }

    @Test func aNoisyPartIsCountedNotTakenAsFlat() throws {
        var tracker = MannerTracker()
        let said = said(["bene", "allora", "quindi", "vengo", "anche", "domani"], from: 0.3, pauses: [3: 0.8])
        try feed(&tracker, to: said.end + 0.3, tones: said.tones)
        let playing = (said.words[3].said.lowerBound - 0.05)...(said.end)
        let measured = tracker.summary(words: said.words, text: "", from: 0.3, to: said.end, excluding: [playing])
        let manner = try #require(measured)
        #expect(manner.phrases.map(\.text) == ["bene allora quindi"])
        #expect(manner.unmeasured == 1)
    }

    @Test func movingThePitchMoreThanUsualIsSaidOfTheTurn() throws {
        var tracker = MannerTracker()
        var now = 0.0
        for index in 0..<8 {
            // The seventh only falls more at the end, which is not a livelier voice; the eighth moves throughout.
            let lively = index == 7
            var tones = (0..<4).map { step in
                Tone(range: (now + 0.3 + Double(step) * 0.4)...(now + 0.69 + Double(step) * 0.4),
                     hz: step.isMultiple(of: 2) ? 160 : lively ? 260 : 175)
            }
            tones.append(Tone(range: (now + 1.9)...(now + 2.4), endHz: index == 6 ? 80 : 140))
            try feed(&tracker, from: now, to: now + 2.7, tones: tones)
            let manner = tracker.summary(words: [], text: "vengo anche domani mattina", from: now + 0.3, to: now + 2.4)
            #expect(manner?.turn?.pitchRange == (lively ? .wider : nil))
            now += 2.7
        }
    }

    /// The same words, one or the other stressed: the span is the right one, also for a word of two letters.
    @Test(arguments: [["oggi", "vengo", "io"], ["io", "vengo", "oggi"], ["domani", "io", "vengo"]])
    func stressFindsTheShortWordToo(_ texts: [String]) throws {
        for stressed in texts.indices {
            let said = said(texts, from: 0.3, wordS: 0.3, loud: [stressed], higher: [stressed])
            var tracker = MannerTracker()
            let manner = try #require(try turn(said, after: 0, in: &tracker))
            #expect(manner.phrases.map(\.text) == [texts.joined(separator: " ")])
            #expect(manner.phrases.first?.stressed == [texts[stressed]])
        }
    }

    /// A short word whose neighbour is loud too, or that is loudest where they meet, may only be next to the one stressed.
    @Test func aShortWordBesideALoudOneIsNotCalledStressed() throws {
        var tracker = MannerTracker()
        // "la" is given a piece of "casa", which is the one stressed.
        try feed(&tracker, to: 2, tones: [Tone(range: 0.3...0.4, hz: 160, amplitude: 0.1),
                                          Tone(range: 0.41...0.8, hz: 230, amplitude: 0.3),
                                          Tone(range: 0.82...1.5, hz: 160, amplitude: 0.1)])
        let words: [TranscriptEvent.Word] = [.init(text: " la", said: 0.3...0.6), .init(text: " casa", said: 0.6...0.95),
                                             .init(text: " nuova", said: 0.95...1.5)]
        let manner = tracker.summary(words: words, text: "", from: 0.3, to: 1.5)
        #expect(manner?.phrases.first?.stressed?.contains("la") != true)
    }

    @Test func theUsualVoiceFollowsTheSpeakerOverTime() throws {
        var tracker = MannerTracker()
        var now = 0.0
        func speak(_ hz: Double, times: Int) throws -> SpokenManner? {
            var last: SpokenManner?
            for _ in 0..<times {
                try feed(&tracker, from: now, to: now + 30.4, tones: [Tone(range: (now + 0.2)...(now + 30.2), hz: hz)])
                last = tracker.summary(words: [], text: "vengo anche domani", from: now + 0.2, to: now + 30.2)
                now += 30.4
            }
            return last
        }
        _ = try speak(150, times: 10)
        #expect(try speak(200, times: 1)?.turn?.pitch == .higher)
        #expect(try speak(200, times: 8)?.turn?.pitch == nil)
    }

    @Test func tinyAndLargeChunksAcrossPCMFormatsAgree() throws {
        let tones = [Tone(range: 0.3...1.4, endHz: 265)]
        var integer = MannerTracker()
        var float = MannerTracker()
        try feed(&integer, to: 1.6, tones: tones, rate: 16_000, chunk: 37, common: .pcmFormatInt16, channels: 2)
        try feed(&float, to: 1.6, tones: tones, rate: 48_000, chunk: 13_001)
        let summary15 = integer.summary(words: words, text: "", from: 0.3, to: 1.4)
        let a = try #require(summary15?.phrases.first)
        let summary16 = float.summary(words: words, text: "", from: 0.3, to: 1.4)
        let b = try #require(summary16?.phrases.first)
        let aChange = try #require(a.endingSt)
        let bChange = try #require(b.endingSt)
        #expect(abs(aChange - bChange) <= 0.11)
        var rounded = b
        rounded.endingSt = aChange
        #expect(a == rounded)
    }

    @Test func framesAgeOutAtThreeMinutes() throws {
        var tracker = MannerTracker()
        try feed(&tracker, to: 1.6, tones: [Tone(range: 0.3...1.4)])
        let silence = try buffer(rate: 8_000, common: .pcmFormatFloat32, channels: 1, capacity: 8_000)
        silence.frameLength = 8_000
        let data = try #require(silence.floatChannelData?[0])
        for index in 0..<8_000 { data[index] = 0 }
        // The last full second before expiry still has the whole phrase.
        for second in 1...178 { tracker.hear(silence, endingAt: 1.6 + Double(second)) }
        let summary17 = tracker.summary(words: words, text: "", from: 0.3, to: 1.4)
        #expect(summary17 != nil)
        for second in 179...181 { tracker.hear(silence, endingAt: 1.6 + Double(second)) }
        let summary18 = tracker.summary(words: words, text: "", from: 0.3, to: 1.4)
        #expect(summary18 == nil)
        try feed(&tracker, from: 182.6, to: 184.2, tones: [Tone(range: 182.9...184, endHz: 260)])
        let summary19 = tracker.summary(words: [], text: "new", from: 182.9, to: 184)
        let recent = try #require(summary19)
        #expect(recent.phrases.first?.ending == .rising)
    }

    @Test func jsonContractOmitsMissingMeasurements() throws {
        let empty = SpokenManner.Phrase(text: "quiet", confidence: .medium)
        let full = SpokenManner.Phrase(text: "ready", pauseBeforeS: 0.8, ending: .rising, endingSt: 5.2,
                                       pitch: .higher, loudness: .louder, pace: .faster, stressed: ["ready"],
                                       confidence: .high, readsAs: .question, readsAsConfidence: .medium)
        let manner = SpokenManner(phrases: [empty, full])
        let data = try SHAFTJSON.encoder().encode(manner)
        let json = try #require(JSONSerialization.jsonObject(with: data) as? [String: [[String: Any]]])
        #expect(Set(json.keys) == ["phrases"])
        let phrases = try #require(json["phrases"])
        #expect(Set(phrases[0].keys) == ["text", "confidence"])
        #expect(Set(phrases[1].keys) == [
            "text", "pause_before_s", "ending", "ending_st", "pitch", "loudness", "pace",
            "stressed", "confidence", "reads_as", "reads_as_confidence"
        ])
        #expect(try SHAFTJSON.decoder().decode(SpokenManner.self, from: data) == manner)
    }

    /// The names the server takes (supervisor/manner.py).
    @Test func jsonContractOfTheComparisons() throws {
        var turn = SpokenManner.Shift()
        turn.pitch = .higher; turn.pitchSt = 3
        turn.loudness = .louder; turn.loudnessDb = 6
        turn.pace = .slower; turn.pacePct = -20
        turn.pitchRange = .wider; turn.pitchRangeSt = 9; turn.pitchRangeUsualSt = 5
        var phrase = SpokenManner.Phrase(text: "domani", pauseBeforeS: 0.6, pitch: .higher, loudness: .louder, pace: .slower,
                                         confidence: .high)
        phrase.pauseUsualS = 0.2; phrase.pitchSt = 3; phrase.loudnessDb = 6; phrase.pacePct = -20
        let manner = SpokenManner(phrases: [phrase], turn: turn, notCompared: .init(loudness: .inputChanged, pauses: .learning),
                                  unmeasured: 2)
        let data = try SHAFTJSON.encoder().encode(manner)
        let json = try #require(JSONSerialization.jsonObject(with: data) as? [String: Any])
        #expect(Set(json.keys) == ["phrases", "turn", "not_compared", "unmeasured"])
        #expect(Set(try #require(json["turn"] as? [String: Any]).keys) == [
            "pitch", "pitch_st", "loudness", "loudness_db", "pace", "pace_pct", "pitch_range", "pitch_range_st",
            "pitch_range_usual_st"
        ])
        #expect(json["not_compared"] as? [String: String] == ["loudness": "input_changed", "pauses": "learning"])
        let first = try #require((json["phrases"] as? [[String: Any]])?.first)
        #expect(Set(first.keys) == ["text", "confidence", "pause_before_s", "pause_usual_s", "pitch", "pitch_st", "loudness",
                                    "loudness_db", "pace", "pace_pct"])
        #expect(try SHAFTJSON.decoder().decode(SpokenManner.self, from: data) == manner)
        #expect(try JSONDecoder().decode(SpokenManner.self, from: JSONEncoder().encode(manner)) == manner)
    }

    @Test func tenSecondsOfVoicedAnalysisIsFarFasterThanRealTime() throws {
        let pcm = try buffer(rate: 48_000, common: .pcmFormatFloat32, channels: 1, capacity: 4_800)
        pcm.frameLength = 4_800
        let data = try #require(pcm.floatChannelData?[0])
        for index in 0..<4_800 {
            let phase = Double(index) * (2 * Double.pi * 160 / 48_000)
            data[index] = Float(0.18 * (sin(phase) + 0.27 * sin(2 * phase)))
        }
        var tracker = MannerTracker()
        let clock = ContinuousClock()
        let duration = clock.measure {
            for step in 1...100 { tracker.hear(pcm, endingAt: Double(step) / 10) }
        }
        #expect(duration < .seconds(3))
        let summary20 = tracker.summary(words: [], text: "voice", from: 0, to: 10)
        let result = try #require(summary20)
        #expect(result.phrases.first?.ending == .level)
    }
}
