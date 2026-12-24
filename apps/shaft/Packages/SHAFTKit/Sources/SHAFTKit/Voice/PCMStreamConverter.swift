import AVFoundation

/// Converts a stream of PCM buffers from one format to another, keeping the resampler's state between buffers so a
/// stream cut into pieces converts as it would whole. Not thread-safe: one stream, one caller at a time.
final class PCMStreamConverter {
    let from: AVAudioFormat
    let to: AVAudioFormat
    private let converter: AVAudioConverter?

    init?(from: AVAudioFormat, to: AVAudioFormat) {
        self.from = from
        self.to = to
        if from == to {
            converter = nil
        } else {
            guard let made = AVAudioConverter(from: from, to: to) else { return nil }
            converter = made
        }
    }

    /// The buffer in the target format (nil: nothing came out yet, or the conversion failed).
    func convert(_ buffer: AVAudioPCMBuffer) -> AVAudioPCMBuffer? {
        guard let converter else { return buffer.frameLength > 0 ? buffer : nil }
        return run(converter, input: buffer, capacityFrames: buffer.frameLength)
    }

    /// What the resampler still holds at the end of the stream.
    func flush() -> AVAudioPCMBuffer? {
        guard let converter else { return nil }
        return run(converter, input: nil, capacityFrames: 4096)
    }

    private func run(_ converter: AVAudioConverter, input: AVAudioPCMBuffer?,
                     capacityFrames: AVAudioFrameCount) -> AVAudioPCMBuffer? {
        let ratio = to.sampleRate / from.sampleRate
        let capacity = AVAudioFrameCount((Double(capacityFrames) * ratio).rounded(.up)) + 1024
        guard let out = AVAudioPCMBuffer(pcmFormat: to, frameCapacity: capacity) else { return nil }
        let feed = InputOnce(input)
        var error: NSError?
        let status = converter.convert(to: out, error: &error) { _, outStatus in
            if let next = feed.take() {
                outStatus.pointee = .haveData
                return next
            }
            outStatus.pointee = feed.ended ? .endOfStream : .noDataNow
            return nil
        }
        if status == .error || out.frameLength == 0 { return nil }
        return out
    }

    /// Hands the converter its one input buffer, then "no data now" (or end of stream when there was none).
    private final class InputOnce: @unchecked Sendable {
        private var buffer: AVAudioPCMBuffer?
        let ended: Bool
        init(_ buffer: AVAudioPCMBuffer?) {
            self.buffer = buffer
            ended = buffer == nil
        }
        func take() -> AVAudioPCMBuffer? {
            defer { buffer = nil }
            return buffer
        }
    }
}
