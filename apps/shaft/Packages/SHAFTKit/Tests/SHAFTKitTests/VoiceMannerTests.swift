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

        try feed(&tracker, from: 7.5, to: 9, tones: [Tone(range: 7.7...8.85, hz: 230, amplitude: 0.22)])
        let summary13 = tracker.summary(words: [], text: "one two three four", from: 7.7, to: 8.85)
        let changed = try #require(summary13)
        #expect(changed.phrases.first?.pitch == .higher)
        #expect(changed.phrases.first?.loudness == .louder)
        #expect(changed.phrases.first?.pace == .faster)

        tracker.reset()
        try feed(&tracker, from: 9, to: 10.5, tones: [Tone(range: 9.2...10.3, hz: 230, amplitude: 0.22)])
        let summary14 = tracker.summary(words: [], text: "one two three four", from: 9.2, to: 10.3)
        let reset = try #require(summary14)
        #expect(reset.phrases.first?.pitch == nil)
        #expect(reset.phrases.first?.loudness == nil)
        #expect(reset.phrases.first?.pace == nil)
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
