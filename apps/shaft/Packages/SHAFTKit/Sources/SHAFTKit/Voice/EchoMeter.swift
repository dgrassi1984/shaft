import AVFoundation
import Foundation

/// How much of what the app plays is still in the microphone after echo cancellation, in numbers only: no audio is kept.
///
/// Both sounds become their energy in four speech bands, one value every 20 ms. The microphone's rise and fall over two
/// seconds is then compared with what was played up to half a second earlier. Its own voice follows the playback; another
/// voice does not. On two generated voices (EchoMeterTests) an echo alone scores well above another voice alone.
///
/// Nothing is computed while nothing plays. While something does: eight small filters, and a comparison twice a second.
final class EchoMeter: @unchecked Sendable {
    struct Reading: Equatable {
        /// How much of the microphone's movement the playback explains, 0…1.
        var share: Double
        /// How loud the echo is against what was played, in dB; nil when `share` is too low for it to mean anything.
        var gain: Double?
        /// From played to heard, seconds: the way through the speaker, the room and the system. Nil as `gain` is.
        var lag: TimeInterval?
        /// How loud the playback was, dBFS.
        var played: Double
        var at: TimeInterval
    }

    /// The readings over one reply.
    struct Span: Equatable {
        var count = 0
        var share = 0.0
        var highest = 0.0
    }

    static let slotS: TimeInterval = 0.02
    static let bands: [Double] = [400, 900, 1800, 3200]
    /// Slots compared at a time, and between two comparisons.
    static let window = 100
    /// The fewest slots a comparison is made on: a second, so a short reply is measured too.
    static let least = 50
    static let every = 25
    /// Slots the microphone may be ahead (the two clocks are read apart) and behind.
    static let lags = -5...26
    /// Energy below which nothing audible is played (about -60 dBFS).
    static let quiet: Float = 1e-6
    /// A shorter silence is a pause between words, not the end of the speech.
    static let gap = 25
    /// Below this share the gain is noise.
    static let told = 0.25

    private let lock = NSLock()
    private var played = EnergyTrack()
    private var heard = EnergyTrack()
    private var reading: Reading?
    private var span = Span()
    /// The slot the span under way began in; nil between two, where a reading belongs to no reply.
    private var spanFrom: Int?
    private var lookedAt = Int.min
    private var onset: Int?
    private var audible = Int.min

    /// What the app plays, as it leaves for the speaker.
    func playing(_ buffer: AVAudioPCMBuffer, at start: TimeInterval) {
        guard buffer.isAudible else { return }          // nothing plays, nothing is computed
        lock.withLock {
            let from = played.add(buffer, at: start)
            guard let last = played.last, let from, from <= last else { return }
            for slot in from...last where played.energy(slot) > Self.quiet {
                if audible == .min || slot - audible > Self.gap { onset = slot }
                audible = max(audible, slot)
            }
        }
    }

    /// What the microphone gives, echo cancellation done.
    func hearing(_ buffer: AVAudioPCMBuffer, at start: TimeInterval) {
        lock.withLock {
            let now = Int(start / Self.slotS)
            guard audible != .min, now - audible <= Self.gap + Self.lags.upperBound else { return }
            _ = heard.add(buffer, at: start)
            guard let mine = heard.last, let theirs = played.last else { return }
            let end = min(mine, theirs + Self.lags.upperBound)
            guard lookedAt == .min || end - lookedAt >= Self.every else { return }
            guard let found = compare(end: end) else { return }
            lookedAt = end
            reading = found
            guard spanFrom != nil else { return }
            span.count += 1
            span.share += found.share
            span.highest = max(span.highest, found.share)
        }
    }

    /// The last comparison, if it is about now.
    func latest(at now: TimeInterval) -> Reading? {
        lock.withLock { reading.flatMap { now - $0.at <= 2 ? $0 : nil } }
    }

    /// How long something has been playing without a silence; nil while nothing is.
    func playingFor(at now: TimeInterval) -> TimeInterval? {
        lock.withLock {
            guard let onset, Double(audible + Self.gap) * Self.slotS >= now else { return nil }
            return max(0, now - Double(onset) * Self.slotS)
        }
    }

    /// A reply begins: what is heard before `now` is not its own.
    func beginSpan(at now: TimeInterval) {
        lock.withLock {
            span = Span()
            spanFrom = Int(now / Self.slotS)
        }
    }

    /// The reply ended: its readings, `share` being their mean.
    func takeSpan() -> Span? {
        lock.withLock {
            defer {
                span = Span()
                spanFrom = nil
            }
            guard span.count > 0 else { return nil }
            return Span(count: span.count, share: span.share / Double(span.count), highest: span.highest)
        }
    }

    /// Under `lock`. The lag at which the playback explains the most, over the `window` slots that end with `end`, or as
    /// many of them as were heard.
    private func compare(end: Int) -> Reading? {
        let first = max(end - Self.window + 1, spanFrom ?? .min)
        guard end - first + 1 >= Self.least else { return nil }
        var count = 0
        for slot in first...end where heard.has(slot) { count += 1 }
        guard count >= Self.least else { return nil }
        let n = Double(count)
        var best: Reading?
        for lag in Self.lags {
            var loud = 0
            for slot in first...end where heard.has(slot) && played.energy(slot - lag) > Self.quiet { loud += 1 }
            guard loud >= count / 2 else { continue }
            var share = 0.0, explained = 0.0, total = 0.0
            for band in Self.bands.indices {
                var sumP = 0.0, sumM = 0.0, sumPP = 0.0, sumMM = 0.0, sumPM = 0.0
                for slot in first...end where heard.has(slot) {
                    let p = Double(played[slot - lag, band]), m = Double(heard[slot, band])
                    sumP += p; sumM += m; sumPP += p * p; sumMM += m * m; sumPM += p * m
                }
                let pp = sumPP - sumP * sumP / n, mm = sumMM - sumM * sumM / n, pm = sumPM - sumP * sumM / n
                total += sumP
                guard pm > 0, pp > 0, mm > 0 else { continue }
                share += min(1, pm * pm / (pp * mm)) / Double(Self.bands.count)
                explained += pm / pp * sumP
            }
            guard total > 0, share > best?.share ?? -1 else { continue }
            best = Reading(share: share, gain: share >= Self.told && explained > 0 ? 10 * log10(explained / total) : nil,
                           lag: share >= Self.told ? Double(lag) * Self.slotS : nil, played: 10 * log10(total / n),
                           at: Double(end + 1) * Self.slotS)
        }
        return best
    }
}

private extension AVAudioPCMBuffer {
    var isAudible: Bool {
        guard let samples = floatChannelData?[0] else { return false }
        return (0..<Int(frameLength)).contains { samples[$0 * stride] != 0 }
    }
}

/// A stream's energy in each band, slot by slot, for the last seconds.
private struct EnergyTrack {
    private static let kept = 256
    private static let bandCount = EchoMeter.bands.count

    private var energies = [Float](repeating: 0, count: kept * bandCount)
    private var slots = [Int](repeating: .min, count: kept)
    private(set) var last: Int?
    private var rate = 0.0
    private var filters: [BandPass] = []
    /// Where the stream is, in seconds: counted from its own frames, set again when the buffers' times have moved away.
    private var clock = 0.0
    private var sums = [Float](repeating: 0, count: bandCount)
    private var frames = 0

    func has(_ slot: Int) -> Bool { slots[index(slot)] == slot }
    subscript(slot: Int, band: Int) -> Float { has(slot) ? energies[index(slot) * Self.bandCount + band] : 0 }
    func energy(_ slot: Int) -> Float { has(slot) ? Self.sum(energies, from: index(slot) * Self.bandCount) : 0 }

    private static func sum(_ values: [Float], from: Int) -> Float {
        (from..<from + bandCount).reduce(0) { $0 + values[$1] }
    }
    private func index(_ slot: Int) -> Int { ((slot % Self.kept) + Self.kept) % Self.kept }

    /// Add a buffer that began at `start`; the first slot it completed, if any.
    mutating func add(_ buffer: AVAudioPCMBuffer, at start: TimeInterval) -> Int? {
        guard let samples = buffer.floatChannelData?[0], buffer.frameLength > 0, buffer.format.sampleRate > 0 else { return nil }
        if rate != buffer.format.sampleRate {
            rate = buffer.format.sampleRate
            filters = EchoMeter.bands.map { BandPass(center: $0, rate: rate) }
            clock = start
            restartSlot()
        } else if abs(start - clock) > EchoMeter.slotS / 2 {
            clock = start
            restartSlot()
        }
        let perSlot = Int((rate * EchoMeter.slotS).rounded()), step = buffer.stride
        var first: Int?
        for frame in 0..<Int(buffer.frameLength) {
            let sample = samples[frame * step]
            for band in filters.indices {
                let out = filters[band].next(sample)
                sums[band] += out * out
            }
            frames += 1
            guard frames == perSlot else { continue }
            // The slot most of this piece fell in.
            let middle = clock + (Double(frame + 1) - Double(perSlot) / 2) / rate
            let slot = Int(middle / EchoMeter.slotS), at = index(slot)
            for band in sums.indices { energies[at * Self.bandCount + band] = sums[band] / Float(perSlot) }
            slots[at] = slot
            last = max(last ?? slot, slot)
            first = first ?? slot
            restartSlot()
        }
        clock += Double(buffer.frameLength) / rate
        return first
    }

    private mutating func restartSlot() {
        frames = 0
        for band in sums.indices { sums[band] = 0 }
    }
}

/// A second-order band-pass filter about an octave and a half wide.
private struct BandPass {
    private let gain: Float, a1: Float, a2: Float
    private var x1: Float = 0, x2: Float = 0, y1: Float = 0, y2: Float = 0

    init(center: Double, rate: Double) {
        let turn = 2 * Double.pi * min(center, rate * 0.45) / rate, alpha = sin(turn) / 2
        gain = Float(alpha / (1 + alpha))
        a1 = Float(-2 * cos(turn) / (1 + alpha))
        a2 = Float((1 - alpha) / (1 + alpha))
    }

    mutating func next(_ x: Float) -> Float {
        let y = gain * (x - x2) - a1 * y1 - a2 * y2
        x2 = x1; x1 = x; y2 = y1; y1 = y
        return y
    }
}
