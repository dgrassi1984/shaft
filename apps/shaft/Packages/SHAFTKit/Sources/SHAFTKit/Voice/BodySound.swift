import AVFoundation
import Foundation
import SoundAnalysis

/// What the sound itself was in one short window of the microphone, whatever the transcriber made of it: Apple's
/// on-device classifier (issue 543).
public struct HeardSound: Sendable, Equatable {
    /// On VoiceClock.
    public var during: ClosedRange<TimeInterval>
    /// How sure it is of a cough, a sneeze, a laugh or the like, and which.
    public var noise: Double
    public var name: String
    /// And of speech.
    public var speech: Double

    public init(during: ClosedRange<TimeInterval>, noise: Double, name: String, speech: Double) {
        self.during = during
        self.noise = noise
        self.name = name
        self.speech = speech
    }

    /// From here a window without speech is one of these sounds: of 70 short words said by synthetic voices one was taken
    /// for one ("Zitto."), and none from `certain` on (2026-12-28).
    static let likely = 0.7
    static let certain = 0.9
    static let noSpeech = 0.3
    /// From here someone is talking, over the cough or beside it.
    static let talking = 0.5
    /// The transcriber's times and the windows are this far apart at most.
    static let margin: TimeInterval = 0.2
    /// They are kept this long: a final result comes up to 4.2 s after the sound.
    public static let keptS: TimeInterval = 10

    /// Whether somebody was talking during `audio` itself: just before it, that may have been its own voice.
    static func isSpeech(in sounds: [HeardSound], during audio: ClosedRange<TimeInterval>) -> Bool {
        sounds.contains { $0.during.overlaps(audio) && $0.speech >= talking }
    }

    private static func near(_ audio: ClosedRange<TimeInterval>, _ sounds: [HeardSound]) -> [HeardSound] {
        sounds.filter { $0.during.upperBound > audio.lowerBound - margin && $0.during.lowerBound < audio.upperBound + margin }
    }

    /// The surest of these sounds heard during `audio`; nil when there was none, or somebody was talking.
    static func noise(in sounds: [HeardSound], during audio: ClosedRange<TimeInterval>) -> HeardSound? {
        let then = near(audio, sounds)
        guard !then.contains(where: { $0.speech >= talking }) else { return nil }
        return then.filter { $0.noise >= likely && $0.speech < noSpeech }.max { $0.noise < $1.noise }
    }
}

/// Classifies the sound the transcriber is given, on a queue of its own: about 4 ms of work for each window. Where the
/// classifier is missing or fails it says nothing, and the words alone decide.
final class BodySoundListener: NSObject, SNResultsObserving, @unchecked Sendable {
    static let noises: Set<String> = ["cough", "sneeze", "sigh", "gasp", "laughter", "giggling", "chuckle_chortle",
                                      "belly_laugh", "snicker", "burp", "hiccup", "breathing", "snoring"]
    static let windowS: TimeInterval = 0.5
    static let overlap = 0.8
    /// Buffers waiting to be classified on a busy device: beyond these the newest are left out, not queued.
    static let mostWaiting = 20

    private let queue = DispatchQueue(label: "shaft.voice.sounds", qos: .userInitiated)
    private let lock = NSLock()
    private var kept: [HeardSound] = []
    private var waiting = 0
    private var failed = false
    /// VoiceClock at the analyzer's frame zero.
    private var zero: TimeInterval = 0
    // On `queue` only.
    private var analyzer: SNAudioStreamAnalyzer?
    private var format: AVAudioFormat?

    private struct Sound: @unchecked Sendable { let buffer: AVAudioPCMBuffer }     // read only, by the transcriber as well

    /// `at`: where the buffer begins, in seconds after `zero` (VoiceClock), so that its times are the transcriber's.
    func hear(_ buffer: AVAudioPCMBuffer, at: TimeInterval, zero: TimeInterval) {
        let takes = lock.withLock {
            guard waiting < Self.mostWaiting else { return false }
            waiting += 1
            return true
        }
        guard takes else { return }
        let sound = Sound(buffer: buffer)
        queue.async { [self] in
            defer { lock.withLock { waiting -= 1 } }
            guard !lock.withLock({ failed }) else { return }
            if analyzer == nil || format != sound.buffer.format {
                lock.withLock { self.zero = zero }
                open(sound.buffer.format)
            }
            analyzer?.analyze(sound.buffer, atAudioFramePosition: AVAudioFramePosition((at * sound.buffer.format.sampleRate).rounded()))
        }
    }

    /// What was heard in the windows that ended after `time`, oldest first.
    func sounds(after time: TimeInterval) -> [HeardSound] {
        lock.withLock { kept.filter { $0.during.upperBound > time } }
    }

    func stop() {
        queue.async { [self] in
            analyzer?.removeAllRequests()
            analyzer = nil
            lock.withLock { failed = true }
        }
    }

    private func open(_ format: AVAudioFormat) {
        analyzer?.removeAllRequests()
        self.format = format
        do {
            let request = try SNClassifySoundRequest(classifierIdentifier: .version1)
            request.windowDuration = CMTime(seconds: Self.windowS, preferredTimescale: 48_000)
            request.overlapFactor = Self.overlap
            let made = SNAudioStreamAnalyzer(format: format)
            try made.add(request, withObserver: self)
            analyzer = made
        } catch { lock.withLock { failed = true } }
    }

    func request(_ request: SNRequest, didProduce result: SNResult) {
        guard let result = result as? SNClassificationResult, result.timeRange.start.isNumeric,
              result.timeRange.duration.isNumeric else { return }
        guard let noise = result.classifications.first(where: { Self.noises.contains($0.identifier) }) else { return }
        let from = lock.withLock { zero } + result.timeRange.start.seconds
        let sound = HeardSound(during: from...(from + max(0, result.timeRange.duration.seconds)), noise: noise.confidence,
                               name: noise.identifier, speech: result.classification(forIdentifier: "speech")?.confidence ?? 0)
        lock.withLock {
            kept.append(sound)
            kept.removeAll { $0.during.upperBound < sound.during.upperBound - HeardSound.keptS }
        }
    }

    func request(_ request: SNRequest, didFailWithError error: Error) { lock.withLock { failed = true } }
}
