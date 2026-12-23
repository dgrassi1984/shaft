import AVFoundation
import Foundation

/// When a voice was last picked up, from the sound's level alone: known at once, where the transcriber's words come up
/// to a second later. It tells a voice from the background by what the background has been, so a steady noise (a car, a
/// fan) is background after a few seconds, whatever its level. It does not tell a voice from a cough or a door: the end
/// of a turn needs the transcriber's words too (VoiceTurn.quiet).
struct VoiceActivityMeter {
    private(set) var voicedUntil: TimeInterval?
    /// The loudest of the last moments: it halves in about a second of anything quieter.
    private(set) var recentLevel: Float = 0
    /// The background's level: it falls at once to anything quieter, and rises slowly under anything louder.
    private var background: Float = 0.002

    /// A voice is this many times the background, and never less than `faintest`.
    static let above: Float = 3
    static let faintest: Float = 0.006
    static let windowS: TimeInterval = 0.02
    /// The background doubles in about two seconds of unbroken louder sound.
    static let rise: Float = 1.007
    static let fade: Float = 0.986

    mutating func hear(_ buffer: AVAudioPCMBuffer, endingAt end: TimeInterval) {
        let frames = Int(buffer.frameLength), rate = buffer.format.sampleRate
        let window = Int(rate * Self.windowS), step = buffer.stride
        guard window > 0, frames > 0 else { return }
        let sample: (Int) -> Float
        if let data = buffer.floatChannelData?[0] {
            sample = { data[$0 * step] }
        } else if let data = buffer.int16ChannelData?[0] {
            sample = { Float(data[$0 * step]) / 32768 }
        } else {
            return
        }
        for from in stride(from: 0, to: frames, by: window) {
            let to = min(from + window, frames)
            let power = (from..<to).reduce(Float(0)) { $0 + sample($1) * sample($1) } / Float(to - from)
            hear(level: power.squareRoot(), endingAt: end - Double(frames - to) / rate)
        }
    }

    mutating func hear(level: Float, endingAt end: TimeInterval) {
        if level > max(background * Self.above, Self.faintest) { voicedUntil = end }
        recentLevel = max(level, recentLevel * Self.fade)
        background = level < background ? max(level, 0.0005) : min(background * Self.rise, level)
    }
}
