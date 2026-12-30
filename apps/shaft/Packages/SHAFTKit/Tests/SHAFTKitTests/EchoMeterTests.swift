import AVFoundation
import Foundation
import Testing
@testable import SHAFTKit

/// Two generated voices, rendered to files and mixed as numbers: nothing is played or recorded. They show that the
/// measure tells the app's own voice from another; they say nothing of Apple's echo cancellation, which only a real
/// iPhone runs (`EchoTrial`).
struct EchoMeterTests {
    private static let rate = 16_000.0
    private static let own = "The boat leaves the harbour at nine. Before you board, check the number of the pier and keep your "
        + "ticket at hand. The crossing takes about two hours and runs close to the islands."
    private static let other = "Wait, I would rather take the later one. Could you look at the afternoon boats instead, please, "
        + "and tell me which of them stop at the second island?"

    /// `text` in one of the Mac's voices, rendered to a file.
    private static func voice(_ name: String, _ text: String) throws -> [Float] {
        let file = FileManager.default.temporaryDirectory.appending(path: "echo-\(UUID().uuidString).wav")
        defer { try? FileManager.default.removeItem(at: file) }
        let say = Process()
        say.executableURL = URL(filePath: "/usr/bin/say")
        say.arguments = ["-v", name, "-o", file.path, "--data-format=LEI16@16000", text]
        try say.run()
        say.waitUntilExit()
        let audio = try AVAudioFile(forReading: file)
        let buffer = try #require(AVAudioPCMBuffer(pcmFormat: audio.processingFormat, frameCapacity: AVAudioFrameCount(audio.length)))
        try audio.read(into: buffer)
        let samples = try #require(buffer.floatChannelData?[0])
        let voice = Array(UnsafeBufferPointer(start: samples, count: Int(buffer.frameLength)))
        try #require(voice.count > Int(4 * rate), "the voice \(name) said nothing")
        return voice
    }

    /// Out of the speaker, distorted, and back after `delay` with a short tail.
    private func echo(_ voice: [Float], gain: Float, delay: TimeInterval = 0.12) -> [Float] {
        let shift = Int(delay * Self.rate), tail: [(Int, Float)] = [(0, 1), (37, 0.4), (113, -0.3), (240, 0.2), (610, 0.1)]
        return voice.indices.map { at in
            tail.reduce(0) { sum, tap in
                let from = at - shift - tap.0
                return from < 0 ? sum : sum + gain * tap.1 * tanh(2.5 * voice[from]) / 2.5
            }
        }
    }

    private func buffer(_ samples: ArraySlice<Float>) throws -> AVAudioPCMBuffer {
        let format = try #require(AVAudioFormat(standardFormatWithSampleRate: Self.rate, channels: 1))
        let buffer = try #require(AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(samples.count)))
        buffer.frameLength = AVAudioFrameCount(samples.count)
        for (at, sample) in samples.enumerated() { buffer.floatChannelData?[0][at] = sample }
        return buffer
    }

    /// Feed both side by side, a tenth of a second at a time; the meter and the time after it.
    private func measured(playing: [Float], hearing: [Float], from start: TimeInterval = 100) throws -> (EchoMeter, TimeInterval) {
        let meter = EchoMeter(), piece = Int(Self.rate / 10)
        meter.beginSpan(at: start)
        var noise = SystemRandomNumberGenerator(), at = 0
        while at + piece <= min(playing.count, hearing.count) {
            let time = start + Double(at) / Self.rate
            try meter.playing(buffer(playing[at..<at + piece]), at: time)
            let room = hearing[at..<at + piece].map { $0 + Float.random(in: -0.001...0.001, using: &noise) }
            try meter.hearing(buffer(room[...]), at: time)
            at += piece
        }
        return (meter, start + Double(at) / Self.rate)
    }

    @Test func itsOwnVoiceIsToldFromAnother() throws {
        let own = try Self.voice("Samantha", Self.own), other = try Self.voice("Daniel", Self.other)
        let length = min(own.count, other.count)
        let mine = Array(own[..<length]), theirs = Array(other[..<length])
        for gain: Float in [1, 0.1, 0.02] {
            let (meter, _) = try measured(playing: mine, hearing: echo(mine, gain: gain))
            let span = try #require(meter.takeSpan())
            #expect(span.count > 5)
            #expect(span.share > 0.5, "an echo at \(gain): \(span)")
        }
        let (meter, _) = try measured(playing: mine, hearing: theirs)
        let span = try #require(meter.takeSpan())
        #expect(span.share < 0.25, "another voice alone: \(span)")
        #expect(meter.takeSpan() == nil, "taken once")
    }

    @Test func theReadingSaysHowLoudAndHowLate() throws {
        let own = try Self.voice("Samantha", Self.own)
        let (meter, end) = try measured(playing: own, hearing: echo(own, gain: 0.1, delay: 0.12))
        let reading = try #require(meter.latest(at: end))
        #expect(abs(try #require(reading.lag) - 0.12) < 0.05, "\(reading)")
        #expect(abs(try #require(reading.gain) + 22) < 6, "\(reading)")
        #expect(meter.latest(at: end + 5) == nil, "an old reading is not about now")
    }

    /// Found in review: a silent microphone was given the first delay tried, -0.1 s.
    @Test func aSilentMicrophoneHasNoDelay() throws {
        let own = try Self.voice("Samantha", Self.own), meter = EchoMeter(), piece = 1600
        let silence = [Float](repeating: 0, count: piece)
        for at in stride(from: 0, to: 40 * piece, by: piece) {
            try meter.playing(buffer(own[at..<at + piece]), at: 100 + Double(at) / Self.rate)
            try meter.hearing(buffer(silence[...]), at: 100 + Double(at) / Self.rate)
        }
        let reading = try #require(meter.latest(at: 104))
        #expect(reading.share == 0)
        #expect(reading.lag == nil)
        #expect(reading.gain == nil)
    }

    /// Found in review: what was still measured after a reply ended was counted with the next one.
    @Test func aReadingAfterTheReplyIsNotTheNextOnes() throws {
        let own = try Self.voice("Samantha", Self.own), heard = echo(own, gain: 0.1)
        let meter = EchoMeter(), piece = 1600
        func feed(_ pieces: Range<Int>) throws {
            for at in pieces.map({ $0 * piece }) {
                try meter.playing(buffer(own[at..<at + piece]), at: 100 + Double(at) / Self.rate)
                try meter.hearing(buffer(heard[at..<at + piece]), at: 100 + Double(at) / Self.rate)
            }
        }
        meter.beginSpan(at: 100)
        try feed(0..<25)
        #expect(meter.takeSpan() != nil)
        try feed(25..<35)
        #expect(meter.takeSpan() == nil)
        meter.beginSpan(at: 103.5)
        try feed(35..<40)
        #expect(meter.takeSpan() == nil, "half a second is too short, and what came before is not its own")
    }

    @Test func nothingIsMeasuredWhileNothingPlays() throws {
        let other = try Self.voice("Daniel", Self.other)
        let (meter, end) = try measured(playing: [Float](repeating: 0, count: other.count), hearing: other)
        #expect(meter.takeSpan() == nil)
        #expect(meter.latest(at: end) == nil)
        #expect(meter.playingFor(at: end) == nil)
    }

    @Test func theTimeSinceTheVoiceBeganStartsAgainAfterASilence() throws {
        let meter = EchoMeter(), tone = (0..<16_000).map { sin(Float($0) * 0.35) * 0.2 }
        try meter.playing(buffer(tone[...]), at: 10)
        #expect(abs(try #require(meter.playingFor(at: 11)) - 1) < 0.05)
        #expect(meter.playingFor(at: 13) == nil)
        try meter.playing(buffer(tone[...]), at: 13)
        #expect(abs(try #require(meter.playingFor(at: 14)) - 1) < 0.05)
    }
}

@MainActor
struct EchoTrialTests {
    @Test(arguments: [VoiceLanguage.en, .it])
    func onlyCountsAreKept(_ language: VoiceLanguage) throws {
        let own = VoiceTurn.normalized(EchoTrial.sentence(language)).split(separator: " ").map(String.init)
        let wait = try #require(EchoTrial.waitWords(language).first)
        #expect(!own.contains(wait), "its own voice would pass for the operator's")
        var audio = VoiceAudioRow(why: .trial, at: 1)
        audio.echo_max = 0.7
        var state = VoiceAudioState()
        state.cancelling = true
        state.echo_share = 0.3
        let base = VoiceLogRow(.audio(audio), state: state)
        let result = EchoTrial.result(.wait, words: [own[1], own[1], "zebra", wait], language: language, row: base)
        #expect(result.words == 4)
        #expect(result.own == min(2, own.filter { $0 == own[1] }.count), "a word is its own as often as it said it")
        #expect(result.said == own.count)
        #expect(result.waited)
        #expect(result.cancelling == true)
        #expect(result.share == 0.3)
        #expect(result.highest == 0.7)
        let sent = String(decoding: try JSONEncoder().encode(EchoTrial.row(base, result)), as: UTF8.self)
        #expect(!sent.contains("zebra"))
    }

    @Test func aWordCountsInTheReadingItWasSaidIn() {
        let heard = EchoTrial.Heard()
        heard.add(TranscriptEvent(text: "guess", isFinal: false, at: 1))
        heard.add(TranscriptEvent(text: "One two", isFinal: true, at: 9, audio: 1...6,
                                  words: [.init(text: "One", said: 1...1.2), .init(text: "two", said: 5...5.3)]))
        heard.add(TranscriptEvent(text: "Three four", isFinal: true, at: 9, audio: 5.5...7))
        #expect(heard.words(during: 0...3) == ["one"])
        #expect(heard.words(during: 4...8) == ["two", "three", "four"])
    }
}

struct VoiceLogRowTests {
    @Test func aRowCarriesTheAudioSStateBesideIt() throws {
        var state = VoiceAudioState()
        state.app = "9.9.9 (9)"
        state.cancelling = false
        state.echo_share = 0.5
        let sound = VoiceSoundRow(kind: .echo, state: "speaking", heard: "a", playing: "b", words: 1, matched: 1, at_s: 2)
        for event in [VoiceLogRow.Event.sound(sound), .audio(VoiceAudioRow(why: .repair, at: 2))] {
            let sent = try JSONSerialization.jsonObject(with: JSONEncoder().encode(VoiceLogRow(event, state: state)))
            let row = try #require(sent as? [String: Any])
            #expect(row["at_s"] as? Double == 2)
            #expect(row["app"] as? String == "9.9.9 (9)")
            #expect(row["cancelling"] as? Bool == false)
            #expect(row["echo_share"] as? Double == 0.5)
            switch event {
            case .sound: #expect(row["kind"] as? String == "echo")
            case .audio:
                #expect(row["kind"] as? String == "audio")
                #expect(row["why"] as? String == "repair")
                #expect(row["heard"] == nil)
            }
        }
    }
}
