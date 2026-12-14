import AVFoundation
import Foundation

/// Audio kept in memory while the operator dictates, at 16 kHz mono 16-bit PCM, up to `maxSeconds` (120 s).
/// Beyond the cap it stops keeping samples and refuses to encode a WAV so the client keeps Apple's on-device text.
public struct DictationClip: Sendable, Equatable {
    public static let sampleRate = 16_000
    public static let channels = 1
    public static let bitsPerSample = 16
    /// Server limit (`docs/app-api.md` §28): clips shorter than 0.2 s or longer than 120 s are refused.
    public static let minSeconds: TimeInterval = 0.2
    public static let maxSeconds: TimeInterval = 120
    public static let maxSamples = sampleRate * Int(maxSeconds)

    public let maxSamples: Int
    public private(set) var samples: [Int16] = []
    /// Set once incoming audio exceeds `maxSamples`: stored samples are dropped and `wavData` returns nil.
    public private(set) var overflowed = false

    public init(maxSamples: Int = DictationClip.maxSamples) {
        self.maxSamples = max(0, maxSamples)
    }

    public var sampleCount: Int { samples.count }
    public var isEmpty: Bool { samples.isEmpty }
    public var duration: TimeInterval { Double(samples.count) / Double(Self.sampleRate) }

    /// Convert a mono Float32 sample in `[-1, 1]` to signed 16-bit PCM. Non-finite NaN maps to 0.
    public static func quantize(_ sample: Float) -> Int16 {
        guard !sample.isNaN else { return 0 }
        let clamped = max(-1.0 as Float, min(1.0 as Float, sample))
        let scaled = (clamped * 32_768.0).rounded()
        if scaled >= Float(Int16.max) { return Int16.max }
        if scaled <= Float(Int16.min) { return Int16.min }
        return Int16(scaled)
    }

    public mutating func append(floats: UnsafeBufferPointer<Float>) {
        guard !overflowed, !floats.isEmpty else { return }
        guard samples.count + floats.count <= maxSamples else {
            overflowed = true
            samples.removeAll(keepingCapacity: false)
            return
        }
        samples.reserveCapacity(samples.count + floats.count)
        for sample in floats {
            samples.append(Self.quantize(sample))
        }
    }

    public mutating func append(_ floats: [Float]) {
        floats.withUnsafeBufferPointer { append(floats: $0) }
    }

    public mutating func append(int16: [Int16]) {
        guard !overflowed, !int16.isEmpty else { return }
        guard samples.count + int16.count <= maxSamples else {
            overflowed = true
            samples.removeAll(keepingCapacity: false)
            return
        }
        samples.append(contentsOf: int16)
    }

    /// Encode the accumulated samples as a 16 kHz mono 16-bit PCM WAV (RIFF header + little-endian PCM16).
    /// Returns nil when the clip exceeded `maxSamples` or is shorter than `minDuration`.
    public func wavData(minDuration: TimeInterval = DictationClip.minSeconds) -> Data? {
        guard !overflowed, !samples.isEmpty, duration >= minDuration else { return nil }
        let byteCount = samples.count * MemoryLayout<Int16>.size
        guard let dataSize = UInt32(exactly: byteCount),
              let riffSize = UInt32(exactly: 36 + byteCount) else { return nil }
        let sampleRate = UInt32(Self.sampleRate)
        let channels = UInt16(Self.channels)
        let bitsPerSample = UInt16(Self.bitsPerSample)
        let blockAlign = channels * (bitsPerSample / 8)
        let byteRate = sampleRate * UInt32(blockAlign)

        var wav = Data()
        wav.reserveCapacity(44 + byteCount)
        wav.append(contentsOf: [0x52, 0x49, 0x46, 0x46])                 // "RIFF"
        wav.appendLittleEndian(riffSize)
        wav.append(contentsOf: [0x57, 0x41, 0x56, 0x45])                 // "WAVE"
        wav.append(contentsOf: [0x66, 0x6D, 0x74, 0x20])                 // "fmt "
        wav.appendLittleEndian(UInt32(16))                               // PCM fmt chunk size
        wav.appendLittleEndian(UInt16(1))                                // PCM audio format
        wav.appendLittleEndian(channels)
        wav.appendLittleEndian(sampleRate)
        wav.appendLittleEndian(byteRate)
        wav.appendLittleEndian(blockAlign)
        wav.appendLittleEndian(bitsPerSample)
        wav.append(contentsOf: [0x64, 0x61, 0x74, 0x61])                 // "data"
        wav.appendLittleEndian(dataSize)
        for sample in samples {
            wav.appendLittleEndian(sample)
        }
        return wav
    }
}

/// Thread-safe tap target that resamples incoming `AVAudioPCMBuffer`s to 16 kHz mono Float32 via `AVAudioConverter`
/// (`PCMStreamConverter`) and accumulates them into a `DictationClip` in memory.
public final class DictationAudioCapture: @unchecked Sendable {
    public static let targetFormat = AVAudioFormat(standardFormatWithSampleRate: Double(DictationClip.sampleRate),
                                                   channels: AVAudioChannelCount(DictationClip.channels))!

    private let lock = NSLock()
    private var converter: PCMStreamConverter?
    private var clip: DictationClip
    private var finished = false

    public init(maxSamples: Int = DictationClip.maxSamples) {
        self.clip = DictationClip(maxSamples: maxSamples)
    }

    public var overflowed: Bool { lock.withLock { clip.overflowed } }

    /// A `@Sendable` tap closure suitable for `MicTranscriber` / `FileTranscriber`.
    public var audioTap: @Sendable (AVAudioPCMBuffer) -> Void {
        { buffer in self.append(buffer) }
    }

    /// Feed one PCM buffer of any format as heard by the transcriber pipeline.
    public func append(_ buffer: AVAudioPCMBuffer) {
        lock.withLock {
            guard !finished, !clip.overflowed, buffer.frameLength > 0 else { return }
            if converter == nil || converter?.from != buffer.format {
                if let previous = converter?.flush() {
                    appendConvertedLocked(previous)
                }
                guard !clip.overflowed else {
                    converter = nil
                    return
                }
                converter = PCMStreamConverter(from: buffer.format, to: Self.targetFormat)
            }
            if let converted = converter?.convert(buffer) {
                appendConvertedLocked(converted)
            }
            if clip.overflowed {
                converter = nil
            }
        }
    }

    /// Flush any remaining resampler frames, encode the WAV bytes and release stored samples.
    public func finish(minDuration: TimeInterval = DictationClip.minSeconds) -> Data? {
        lock.withLock {
            guard !finished else { return nil }
            finished = true
            if !clip.overflowed, let trailing = converter?.flush() {
                appendConvertedLocked(trailing)
            }
            converter = nil
            let wav = clip.wavData(minDuration: minDuration)
            clip = DictationClip(maxSamples: 0)
            return wav
        }
    }

    private func appendConvertedLocked(_ buffer: AVAudioPCMBuffer) {
        guard let channel = buffer.floatChannelData?[0], buffer.frameLength > 0 else { return }
        clip.append(floats: UnsafeBufferPointer(start: channel, count: Int(buffer.frameLength)))
    }
}

private extension Data {
    mutating func appendLittleEndian<T: FixedWidthInteger>(_ value: T) {
        var le = value.littleEndian
        Swift.withUnsafeBytes(of: &le) { append(contentsOf: $0) }
    }
}
