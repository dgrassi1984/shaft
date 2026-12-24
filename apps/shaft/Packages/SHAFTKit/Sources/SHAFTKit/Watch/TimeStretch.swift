import Foundation

/// Speech played faster or slower with its pitch kept. watchOS has no time-pitch unit, and the player that has one
/// (AVAudioPlayer) cannot play inside the engine that cancels the echo of what it plays.
///
/// Overlap-add with a search (WSOLA): pieces of the sound are laid closer together or further apart, each moved by a few
/// milliseconds to where it best continues the one before.
enum TimeStretch {
    static func stretch(_ samples: [Float], speed: Double, rate: Double) -> [Float] {
        let hop = Int(rate * 0.015), reach = Int(rate * 0.008)
        guard speed > 0, abs(speed - 1) > 0.01, hop > 0, samples.count > 4 * hop + reach else { return samples }
        var out = [Float]()
        out.reserveCapacity(Int(Double(samples.count) / speed) + 2 * hop)
        out += samples[0..<hop]
        var tail = hop                                   // where the piece laid last would go on
        var piece = 1
        while true {
            let ideal = Int(Double(piece * hop) * speed)
            let from = max(0, ideal - reach), to = min(samples.count - 2 * hop, ideal + reach)
            guard from <= to, tail + hop <= samples.count else { break }
            var best = from, bestScore = -Float.infinity
            for at in stride(from: from, through: to, by: 2) {
                var product: Float = 0, energy: Float = 1e-9
                for i in stride(from: 0, to: hop, by: 4) {
                    product += samples[tail + i] * samples[at + i]
                    energy += samples[at + i] * samples[at + i]
                }
                let score = product / energy.squareRoot()
                if score > bestScore { (best, bestScore) = (at, score) }
            }
            for i in 0..<hop {
                let mix = Float(i) / Float(hop)
                out.append(samples[tail + i] * (1 - mix) + samples[best + i] * mix)
            }
            tail = best + hop
            piece += 1
        }
        if tail < samples.count { out += samples[tail..<min(samples.count, tail + hop)] }
        return out
    }
}
