import AVFoundation
import Foundation
import Testing
@testable import SHAFTKit

struct VoiceActivityMeterTests {
    /// Feed `seconds` of a level, 20 ms at a time, from `at`; the time after it.
    private func feed(_ meter: inout VoiceActivityMeter, _ level: Float, _ seconds: Double, from at: Double) -> Double {
        let steps = Int((seconds / VoiceActivityMeter.windowS).rounded())
        for step in 1...steps { meter.hear(level: level, endingAt: at + Double(step) * VoiceActivityMeter.windowS) }
        return at + Double(steps) * VoiceActivityMeter.windowS
    }

    @Test func aVoiceInAQuietRoomEndsWhenItStops() throws {
        var meter = VoiceActivityMeter()
        var at = feed(&meter, 0.001, 1, from: 0)
        #expect(meter.voicedUntil == nil)
        at = feed(&meter, 0.08, 0.6, from: at)
        let stopped = at
        _ = feed(&meter, 0.001, 2, from: at)
        #expect(abs(try #require(meter.voicedUntil) - stopped) < 0.021)
    }

    /// Guarded: in a car the noise never stops, and was taken for a voice that never stops.
    @Test func aSteadyNoiseBecomesBackgroundAndAVoiceOverItIsStillHeard() throws {
        var meter = VoiceActivityMeter()
        var at = feed(&meter, 0.02, 8, from: 0)
        let settled = try #require(meter.voicedUntil)
        #expect(settled < 4, "\(settled)")
        at = feed(&meter, 0.12, 0.5, from: at)
        let stopped = at
        _ = feed(&meter, 0.02, 2, from: at)
        #expect(abs(try #require(meter.voicedUntil) - stopped) < 0.021)
    }

    @Test(arguments: [AVAudioCommonFormat.pcmFormatFloat32, .pcmFormatInt16])
    func aBufferIsTimedFromItsEnd(_ common: AVAudioCommonFormat) throws {
        let format = try #require(AVAudioFormat(commonFormat: common, sampleRate: 16000, channels: 1, interleaved: true))
        let buffer = try #require(AVAudioPCMBuffer(pcmFormat: format, frameCapacity: 16000))
        buffer.frameLength = 16000                                // a second: 0.4 s of voice, then silence
        for i in 0..<16000 {
            let value: Float = i < 6400 ? (i % 2 == 0 ? 0.1 : -0.1) : 0
            if let data = buffer.floatChannelData { data[0][i] = value }
            if let data = buffer.int16ChannelData { data[0][i] = Int16(value * 32767) }
        }
        var meter = VoiceActivityMeter()
        meter.hear(buffer, endingAt: 11)
        #expect(abs(try #require(meter.voicedUntil) - 10.4) < 0.001)
    }
}
