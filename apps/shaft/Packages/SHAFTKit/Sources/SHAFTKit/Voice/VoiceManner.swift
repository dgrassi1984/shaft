import Accelerate
import AVFoundation
import Foundation

/// Measurements of how the operator said a turn, sent beside its transcript (`manner`, docs/app-api.md).
public struct SpokenManner: Codable, Sendable, Equatable {
    public var phrases: [Phrase]

    public init(phrases: [Phrase] = []) {
        self.phrases = phrases
    }

    public struct Phrase: Codable, Sendable, Equatable {
        public enum Ending: String, Codable, Sendable { case rising, falling, level }
        public enum Pitch: String, Codable, Sendable { case higher, lower }
        public enum Loudness: String, Codable, Sendable { case louder, softer }
        public enum Pace: String, Codable, Sendable { case faster, slower }
        public enum Confidence: String, Codable, Sendable { case medium, high }
        public enum Reading: String, Codable, Sendable { case question }
        public enum ReadingConfidence: String, Codable, Sendable { case low, medium }

        public var text: String
        public var pauseBeforeS: Double?
        public var ending: Ending?
        public var endingSt: Double?
        public var pitch: Pitch?
        public var loudness: Loudness?
        public var pace: Pace?
        public var stressed: [String]?
        public var confidence: Confidence
        public var readsAs: Reading?
        public var readsAsConfidence: ReadingConfidence?

        public init(text: String, pauseBeforeS: Double? = nil, ending: Ending? = nil, endingSt: Double? = nil,
                    pitch: Pitch? = nil, loudness: Loudness? = nil, pace: Pace? = nil, stressed: [String]? = nil,
                    confidence: Confidence, readsAs: Reading? = nil, readsAsConfidence: ReadingConfidence? = nil) {
            self.text = text
            self.pauseBeforeS = pauseBeforeS
            self.ending = ending
            self.endingSt = endingSt
            self.pitch = pitch
            self.loudness = loudness
            self.pace = pace
            self.stressed = stressed
            self.confidence = confidence
            self.readsAs = readsAs
            self.readsAsConfidence = readsAsConfidence
        }
    }
}

/// Keeps one rolling PCM window and compact measurements. The owner serializes capture, summaries, and reset.
struct MannerTracker {
    private static let analysisRate = 8_000.0       // Preserve speech pitch while making lag searches cheap.
    private static let hopS = 0.01                  // Resolve short changes in pitch and level.
    private static let windowS = 0.04               // Include nearly three periods at the lowest pitch.
    private static let hop = Int(analysisRate * hopS)
    private static let window = Int(analysisRate * windowS)
    private static let minHz = 70.0                 // Keep low speaking voices in range.
    private static let maxHz = 450.0                // Keep high speaking voices in range.
    private static let minLag = Int((analysisRate / maxHz).rounded())
    private static let maxLag = Int((analysisRate / minHz).rounded())
    private static let historyS = 180.0             // Cover delayed transcripts without keeping a session of frames.
    private static let capacity = Int(historyS / hopS)
    private static let clockGapS = 0.08              // Re-anchor on missing buffers while tolerating callback jitter.
    private static let timeEpsilonS = 0.000_001     // Keep exact pause thresholds stable under clock arithmetic.
    private static let floorDB = -75.0               // Keep digital silence finite and ignore quantization noise.
    private static let backgroundS = 3.0            // Adapt to a new noise bed over the next few seconds.
    private static let quietHops = Int(backgroundS / hopS)
    private static let quietQuantile = 0.20          // Let quiet frames outweigh intermittent clicks and breaths.
    private static let levelBinDB = 1.0             // Keep noise and level bins finer than the comparison threshold.
    private static let voicedDB = 10.0              // Require a clear margin over the background.
    private static let highDB = 18.0                // Reserve high confidence for clean speech.
    private static let voicedPeriodicity: Float = 0.72  // Reject sounds without a regularly repeating waveform.
    private static let highPeriodicity: Float = 0.85    // Reserve high confidence for stable pitch evidence.
    private static let octavePeak: Float = 0.94      // Prefer the first peak near the best to avoid doubled periods.
    private static let minVoicedS = 0.25             // Abstain on brief periodic sounds.
    private static let echoFraction = 0.10           // Reject phrases with material playback overlap.
    private static let phraseGapS = 0.5              // Split at substantial silences between timed words.
    private static let reportedPauseS = 0.6          // Omit short hesitation from the summary.
    private static let maxTurnPauseS = 20.0          // Ignore idle time between distant turns.
    private static let sentenceEnds: Set<Character> = [".", "?", "!", "…"]  // Respect transcript sentence boundaries.
    private static let sentenceClosers: Set<Character> = ["”", "’", "\"", "'", ")", "]", "}"]
    private static let voicedGapS = 0.13             // Bridge an unvoiced consonant ("pronto") within the final stretch.
    private static let minEndingS = 0.16             // Require enough final voicing for two independent estimates.
    private static let endingS = 0.35                // Compare the end of the last voiced stretch with its body.
    private static let endingTailS = 0.08            // Use a tail median to resist creaky frames.
    private static let endingBodyS = 0.12            // Take the reference from the nearby phrase body.
    private static let creakS = 0.25                 // Look this far past the last pitch for more voice.
    private static let creakDB = 15.0                // Leave out breath and room sound after the word.
    private static let minCreakS = 0.05              // Ignore the release of a final consonant.
    private static let minEndingGroup = 3            // Require multiple estimates at both ends of the comparison.
    private static let smoothingRadius = 2           // Suppress isolated pitch errors with a five-frame median.
    private static let octaveToleranceST = 2.5       // Correct abrupt near-octave drops at the end of the stretch.
    private static let semitonesPerOctave = 12.0      // Express pitch distances on a perceptual log scale.
    private static let notableST = 2.5               // Ignore small differences in contour and typical pitch.
    private static let notableDB = 5.0               // Ignore small differences in typical level.
    private static let notablePace = 0.30            // Ignore modest differences in words per second.
    private static let questionST = 3.5              // Require a stronger rise for a tentative reading.
    private static let clearerQuestionST = 5.0        // A strong, clean rise can support a medium-confidence reading.
    private static let baselineS = 6.0               // Require several seconds of this speaker before comparing turns.
    private static let pitchBinST = 0.25             // Keep median pitch bins well below the comparison threshold.
    private static let paceBin = 0.1                 // Keep median pace bins finer than a perceptible change.
    private static let maxPace = 20.0                // Bound the pace histogram above plausible word rates.
    private static let minStressWords = 3            // Need neighboring words for relative prominence.
    private static let minStressLetters = 3
    private static let maxStresses = 2               // Report only the clearest words.
    private static let stressPeakQuantile = 0.90     // Keep the peak cue without depending on one extreme frame.
    private static let maxDeclinationSTPerS = 4.0    // Remove gradual pitch fall without fitting a local accent away.
    private static let minPitchSpreadST = 1.7        // Keep small pitch differences from inflating z-scores.
    private static let minLevelSpreadDB = 2.5        // Keep small level differences from inflating z-scores.
    private static let stressCueZ = 0.65             // Require both cues: pitch alone cannot win. Word lengths are estimated (MannerAlignment), so no cue.
    private static let stressScore = 1.0             // Require prominence above ordinary variation in the phrase.
    private static let stressSeparation = 0.55       // Abstain if words near the cutoff are too close to distinguish.

    private struct Frame {
        var time: TimeInterval
        var level: Double
        var pitchST: Double?
        var periodicity: Float
        var background: Double

        var marginDB: Double { level - background }
        var voiced: Bool { pitchST != nil && marginDB >= MannerTracker.voicedDB }
    }

    /// Fixed bins keep medians available after the corresponding frames have aged out.
    private struct Histogram {
        let lower: Double
        let step: Double
        var bins: [Int]
        var total = 0

        init(_ lower: Double, _ upper: Double, step: Double) {
            self.lower = lower
            self.step = step
            bins = Array(repeating: 0, count: Int(((upper - lower) / step).rounded(.up)) + 1)
        }

        mutating func add(_ value: Double, count: Int = 1) {
            let bin = min(bins.count - 1, max(0, Int(((value - lower) / step).rounded())))
            bins[bin] += count
            total += count
        }

        func quantile(_ fraction: Double) -> Double? {
            guard total > 0 else { return nil }
            let target = Int((Double(total - 1) * fraction).rounded(.down))
            var seen = 0
            for (index, count) in bins.enumerated() {
                seen += count
                if seen > target { return lower + Double(index) * step }
            }
            return nil
        }
    }

    private var samples = Array(repeating: Float(0), count: MannerTracker.window)
    private var sampleCount = 0
    private var phase = 0.0
    private var sampleSum: Float = 0
    private var inputCount = 0
    private var inputStartAt: TimeInterval?
    private var inputFrames = 0
    private var inputRate: Double?
    private var powers = Array(repeating: (sum: 0.0, count: 0), count: MannerTracker.window / MannerTracker.hop)
    private var powerIndex = 0
    private var hopPower = 0.0
    private var hopInputCount = 0
    private var correlations = Array(repeating: Float(0), count: MannerTracker.maxLag + 2)

    private var frames = Array<Frame?>(repeating: nil, count: MannerTracker.capacity)
    private var frameCount = 0
    private var nextFrame = 0
    private var recentCount = 0
    private var quiet = Histogram(MannerTracker.floorDB, 0, step: MannerTracker.levelBinDB)
    private var background = MannerTracker.floorDB
    private var usualPitch = Histogram(MannerTracker.pitchST(MannerTracker.minHz),
                                       MannerTracker.pitchST(MannerTracker.maxHz), step: MannerTracker.pitchBinST)
    private var usualLevel = Histogram(MannerTracker.floorDB, 0, step: MannerTracker.levelBinDB)
    private var usualPace = Histogram(0, MannerTracker.maxPace, step: MannerTracker.paceBin)
    private var summarizedThrough: TimeInterval = -.infinity

    mutating func hear(_ buffer: AVAudioPCMBuffer, endingAt end: TimeInterval) {
        let count = Int(buffer.frameLength), rate = buffer.format.sampleRate, stride = buffer.stride
        guard count > 0, rate.isFinite, rate >= Self.analysisRate, end.isFinite else { return }
        let sample: (Int) -> Float
        if let data = buffer.floatChannelData?[0] {
            sample = { data[$0 * stride] }
        } else if let data = buffer.int16ChannelData?[0] {
            sample = { Float(data[$0 * stride]) / -Float(Int16.min) }
        } else if let data = buffer.int32ChannelData?[0] {
            sample = { Float(data[$0 * stride]) / -Float(Int32.min) }
        } else if buffer.format.commonFormat == .pcmFormatFloat64,
                  let data = buffer.audioBufferList.pointee.mBuffers.mData?.assumingMemoryBound(to: Double.self) {
            sample = { Float(data[$0 * stride]) }
        } else {
            return
        }

        let start = end - Double(count) / rate
        let expected = inputStartAt.map { $0 + Double(inputFrames) / (inputRate ?? rate) } ?? start
        let hasGap = start - expected > Self.clockGapS
        if inputRate != rate || hasGap {
            inputStartAt = hasGap ? start : expected
            inputFrames = 0
            sampleCount = 0
            phase = 0
            sampleSum = 0
            inputCount = 0
            powerIndex = 0
            hopPower = 0
            hopInputCount = 0
            inputRate = rate
        }
        if hasGap {
            quiet = Histogram(Self.floorDB, 0, step: Self.levelBinDB)
            recentCount = 0
        }

        // Average each group for pitch. Measure level before decimation so wideband noise is still counted.
        let origin = inputStartAt ?? start
        for index in 0..<count {
            let value = sample(index)
            let pcm = value.isFinite ? value : 0
            sampleSum += pcm
            inputCount += 1
            hopPower += Double(pcm) * Double(pcm)
            hopInputCount += 1
            phase += Self.analysisRate
            guard phase >= rate else { continue }
            phase -= rate
            samples[sampleCount] = sampleSum / Float(inputCount)
            sampleSum = 0
            inputCount = 0
            sampleCount += 1
            if sampleCount.isMultiple(of: Self.hop) {
                powers[powerIndex] = (hopPower, hopInputCount)
                powerIndex = (powerIndex + 1) % powers.count
                hopPower = 0
                hopInputCount = 0
            }
            if sampleCount == Self.window {
                analyze(at: origin + (Double(inputFrames + index + 1) / rate - Self.windowS / 2))
                samples.withUnsafeMutableBufferPointer { samples in
                    if let base = samples.baseAddress {
                        memmove(base, base + Self.hop, (Self.window - Self.hop) * MemoryLayout<Float>.stride)
                    }
                }
                sampleCount -= Self.hop
            }
        }
        inputFrames += count
        discardFrames(before: origin + Double(inputFrames) / rate - Self.historyS)
    }

    private mutating func analyze(at time: TimeInterval) {
        let power = powers.reduce(0) { $0 + $1.sum } / Double(powers.reduce(0) { $0 + $1.count })
        let level = max(Self.floorDB, 10 * log10(power))
        let (hz, periodicity): (Double?, Float) = level >= background + Self.voicedDB ? fundamental() : (nil, 0)
        if recentCount == Self.quietHops {
            if let old = frames[frameIndex(back: recentCount)], old.pitchST == nil {
                quiet.add(old.level, count: -1)
            }
        } else {
            recentCount += 1
        }
        if hz == nil { quiet.add(level) }
        background = quiet.quantile(Self.quietQuantile) ?? background
        let frame = Frame(time: time, level: level, pitchST: hz.map(Self.pitchST),
                          periodicity: periodicity, background: background)
        frames[nextFrame] = frame
        frameCount = min(Self.capacity, frameCount + 1)
        nextFrame = (nextFrame + 1) % Self.capacity
    }

    private func frameIndex(back offset: Int) -> Int { (nextFrame + Self.capacity - offset) % Self.capacity }

    private mutating func discardFrames(before cutoff: TimeInterval) {
        while frameCount > 0 {
            let oldest = frameIndex(back: frameCount)
            guard let frame = frames[oldest], frame.time < cutoff else { break }
            frames[oldest] = nil
            frameCount -= 1
        }
    }

    /// Use the same overlap at every lag. Center both blocks to reject DC and normalize for their energies.
    private mutating func fundamental() -> (Double?, Float) {
        let length = Self.window - Self.maxLag - 1
        let n = vDSP_Length(length)
        samples.withUnsafeBufferPointer { samples in
            guard let base = samples.baseAddress else { return }
            var sum: Float = 0
            var power: Float = 0
            vDSP_sve(base, 1, &sum, n)
            vDSP_svesq(base, 1, &power, n)
            let energy = power - sum * sum / Float(length)
            var shiftedSum = sum
            var shiftedPower = power
            for lag in 1...(Self.maxLag + 1) {
                let first = base[lag - 1], last = base[lag + length - 1]
                shiftedSum += last - first
                shiftedPower += last * last - first * first
                guard lag >= Self.minLag - 1 else { continue }
                var cross: Float = 0
                let shiftedEnergy = shiftedPower - shiftedSum * shiftedSum / Float(length)
                if energy > 0, shiftedEnergy > 0 {
                    vDSP_dotpr(base, 1, base + lag, 1, &cross, n)
                    let covariance = cross - sum * shiftedSum / Float(length)
                    correlations[lag] = min(1, max(0, covariance / (energy * shiftedEnergy).squareRoot()))
                } else {
                    correlations[lag] = 0
                }
            }
        }
        let lags = Self.minLag...Self.maxLag
        var best: Float = 0
        for lag in lags where isPeak(lag) { best = max(best, correlations[lag]) }
        let threshold = max(Self.voicedPeriodicity, best * Self.octavePeak)
        guard best >= threshold, let lag = lags.first(where: { isPeak($0) && correlations[$0] >= threshold }) else {
            return (nil, best)
        }

        let left = correlations[lag - 1], peak = correlations[lag], right = correlations[lag + 1]
        let curvature = left - 2 * peak + right
        let fraction = curvature < 0 ? (left - right) / (2 * curvature) : 0
        return (min(Self.maxHz, max(Self.minHz, Self.analysisRate / (Double(lag) + Double(fraction)))), peak)
    }

    private func isPeak(_ lag: Int) -> Bool {
        correlations[lag] >= correlations[lag - 1] && correlations[lag] > correlations[lag + 1]
    }

    private struct Segment {
        var text: String
        var words: ArraySlice<TranscriptEvent.Word>
        var range: ClosedRange<TimeInterval>
        var pause: TimeInterval?
    }

    /// The frames between two moments, for `MannerAlignment`.
    func heard(from: TimeInterval, to: TimeInterval) -> [MannerAlignment.Frame] {
        (0..<frameCount).compactMap { index in
            guard let frame = frames[frameIndex(back: frameCount - index)], frame.time >= from, frame.time <= to
            else { return nil }
            return .init(at: frame.time, level: Float(frame.level), voiced: frame.voiced)
        }
    }

    mutating func summary(words: [TranscriptEvent.Word], text: String, from: TimeInterval, to: TimeInterval,
                          excluding: [ClosedRange<TimeInterval>] = [],
                          previousSpeechEndedAt: TimeInterval? = nil) -> SpokenManner? {
        guard from.isFinite, to.isFinite, from <= to else { return nil }
        let turnFrames = (0..<frameCount).compactMap { index -> Frame? in
            guard let frame = frames[frameIndex(back: frameCount - index)],
                  frame.time >= from, frame.time <= to else { return nil }
            return frame
        }
        guard !turnFrames.isEmpty else { return nil }
        let segments = Self.segments(words: words, text: text, range: from...to, frames: turnFrames)
        let ready = Double(usualPitch.total) * Self.hopS >= Self.baselineS
        let referencePitch = ready ? usualPitch.quantile(0.5) : nil
        let referenceLevel = ready ? usualLevel.quantile(0.5) : nil
        let referencePace = ready ? usualPace.quantile(0.5) : nil
        var phrases: [SpokenManner.Phrase] = []

        for (index, segment) in segments.enumerated() {
            let previousEnd = index > 0 ? segments[index - 1].range.upperBound : -.infinity
            let voiced = turnFrames.filter { $0.time > previousEnd && segment.range.contains($0.time) && $0.voiced }
            let overlapping = voiced.count { frame in excluding.contains { $0.contains(frame.time) } }
            guard Double(overlapping) <= Double(voiced.count) * Self.echoFraction else { continue }
            let usable = voiced.filter { frame in
                let half = Self.windowS / 2
                return !excluding.contains { $0.overlaps((frame.time - half)...(frame.time + half)) }
            }
            guard Double(usable.count) * Self.hopS >= Self.minVoicedS,
                  let first = usable.first, let last = usable.last,
                  let margin = Self.median(usable.map(\.marginDB)), margin >= Self.voicedDB else { continue }

            let high = margin >= Self.highDB &&
                (Self.median(usable.map { Double($0.periodicity) }) ?? 0) >= Double(Self.highPeriodicity)
            var phrase = SpokenManner.Phrase(text: segment.text, confidence: high ? .high : .medium)
            if let previous = previousSpeechEndedAt, index == 0 {
                let gap = (segment.words.first?.said.lowerBound ?? first.time) - previous
                if gap + Self.timeEpsilonS >= Self.reportedPauseS, gap - Self.timeEpsilonS <= Self.maxTurnPauseS {
                    phrase.pauseBeforeS = Self.round(gap)
                }
            } else if let pause = segment.pause, pause + Self.timeEpsilonS >= Self.reportedPauseS {
                phrase.pauseBeforeS = Self.round(pause)
            }
            let change = Self.ending(usable)
            // Voice that goes on without a pitch (a creaky last syllable) most often falls: level is not said of it.
            let creaks = turnFrames.count { frame in
                frame.time > last.time && frame.time <= last.time + Self.creakS && !frame.voiced
                    && frame.marginDB >= Self.voicedDB && frame.level > last.level - Self.creakDB
            }
            if let change, abs(change) >= Self.notableST || Double(creaks) * Self.hopS < Self.minCreakS {
                phrase.ending = change >= Self.notableST ? .rising : change <= -Self.notableST ? .falling : .level
                phrase.endingSt = Self.round(change)
                if change >= Self.questionST, !phrase.text.contains("?") {
                    phrase.readsAs = .question
                    phrase.readsAsConfidence = high && change >= Self.clearerQuestionST ? .medium : .low
                }
            }

            let pitch = Self.median(usable.compactMap(\.pitchST))
            let level = Self.median(usable.map(\.level))
            let count = segment.words.isEmpty ? segment.text.split(whereSeparator: \.isWhitespace).count :
                segment.words.count
            let span = max(Self.hopS, last.time - first.time + Self.hopS)
            let pace = count > 0 && !excluding.contains { $0.overlaps(segment.range) } ? Double(count) / span : nil
            if let pitch, let referencePitch, abs(pitch - referencePitch) >= Self.notableST {
                phrase.pitch = pitch > referencePitch ? .higher : .lower
            }
            if let level, let referenceLevel, abs(level - referenceLevel) >= Self.notableDB {
                phrase.loudness = level > referenceLevel ? .louder : .softer
            }
            if let pace, let referencePace, abs(pace - referencePace) >= referencePace * Self.notablePace {
                phrase.pace = pace > referencePace ? .faster : .slower
            }
            phrase.stressed = Self.stress(words: segment.words, frames: usable)

            if phrase.pauseBeforeS != nil || phrase.ending != nil || phrase.pitch != nil || phrase.loudness != nil ||
                phrase.pace != nil || phrase.stressed != nil {
                phrases.append(phrase)
            }

            // All phrases compare with the baseline as it stood before this turn.
            var fresh = 0
            for frame in usable where frame.time > summarizedThrough {
                if let pitch = frame.pitchST {
                    usualPitch.add(pitch)
                    usualLevel.add(frame.level)
                    fresh += 1
                }
            }
            if let pace, fresh > 0, segment.range.lowerBound >= summarizedThrough {
                usualPace.add(pace, count: fresh)
            }
        }
        summarizedThrough = max(summarizedThrough, to)
        return phrases.isEmpty ? nil : SpokenManner(phrases: phrases)
    }

    /// What a summary made on a copy of this learnt of the speaker's usual voice.
    mutating func learn(from copy: MannerTracker) {
        usualPitch = copy.usualPitch
        usualLevel = copy.usualLevel
        usualPace = copy.usualPace
        summarizedThrough = copy.summarizedThrough
    }

    mutating func reset() { self = Self() }

    private static func segments(words: [TranscriptEvent.Word], text: String, range: ClosedRange<TimeInterval>,
                                 frames: [Frame]) -> [Segment] {
        let words = words.filter { $0.said.overlaps(range) }
        guard !words.isEmpty else { return [Segment(text: text, words: [], range: range)] }

        var result: [Segment] = []
        var start = 0
        var pause: Double?
        func append(through end: Int) {
            let group = words[start...end]
            let text = group.map(\.text).joined().trimmingCharacters(in: .whitespacesAndNewlines)
            let from = max(range.lowerBound, words[start].said.lowerBound)
            let to = min(range.upperBound, max(words[start].said.upperBound, words[end].said.upperBound))
            result.append(Segment(text: text, words: group, range: from...to, pause: pause))
        }
        for index in words.indices.dropFirst() {
            let previous = words[index - 1]
            let gap = words[index].said.lowerBound - previous.said.upperBound
            let silence = gap + timeEpsilonS >= phraseGapS &&
                quietGap(previous.said.upperBound...words[index].said.lowerBound, frames: frames)
            let last = previous.text.last { !$0.isWhitespace && !sentenceClosers.contains($0) }
            if silence || last.map(sentenceEnds.contains) == true {
                append(through: index - 1)
                start = index
                pause = silence ? gap : nil
            }
        }
        append(through: words.count - 1)
        return result
    }

    private static func quietGap(_ gap: ClosedRange<TimeInterval>, frames: [Frame]) -> Bool {
        // A centered window touching either word cannot independently confirm the gap.
        let interior = (gap.lowerBound + windowS / 2)...(gap.upperBound - windowS / 2)
        let inside = frames.filter { interior.contains($0.time) }
        return Double(inside.count + 1) * hopS + timeEpsilonS >= interior.upperBound - interior.lowerBound &&
            inside.allSatisfy { $0.marginDB < voicedDB }
    }

    private static func ending(_ frames: [Frame]) -> Double? {
        guard let last = frames.last else { return nil }
        var start = frames.count - 1
        while start > 0, frames[start].time - frames[start - 1].time <= voicedGapS,
              last.time - frames[start - 1].time <= endingS + endingBodyS {
            start -= 1
        }
        let stretch = Array(frames[start...])
        guard last.time - stretch[0].time + hopS >= minEndingS,
              Double(stretch.count) * hopS >= minEndingS else { return nil }
        let pitches = stretch.compactMap(\.pitchST)
        var smooth: [Double] = []
        for index in pitches.indices {
            let low = max(0, index - smoothingRadius)
            let high = min(pitches.count - 1, index + smoothingRadius)
            var pitch = median(pitches[low...high]) ?? pitches[index]
            if last.time - stretch[index].time <= endingBodyS, let previous = smooth.last,
               abs(previous - pitch - semitonesPerOctave) <= octaveToleranceST {
                pitch += semitonesPerOctave
            }
            smooth.append(pitch)
        }
        let first = max(stretch[0].time, last.time - endingS - endingBodyS)
        let bodyEnd = max(last.time - endingS, first + endingTailS)
        let indices = stretch.indices
        let body = indices.filter { stretch[$0].time <= bodyEnd }.map { smooth[$0] }
        let tail = indices.filter { stretch[$0].time > max(bodyEnd, last.time - endingTailS) }.map { smooth[$0] }
        guard body.count >= minEndingGroup, tail.count >= minEndingGroup,
              let reference = median(body), let end = median(tail) else { return nil }
        return end - reference
    }

    private struct WordCues {
        var text: String
        var time: Double
        var pitch: Double
        var level: Double
    }

    private static func stress(words: ArraySlice<TranscriptEvent.Word>, frames: [Frame]) -> [String]? {
        guard words.count >= minStressWords else { return nil }
        var cues: [WordCues] = []
        for word in words {
            let text = word.text.trimmingCharacters(in: .whitespacesAndNewlines.union(.punctuationCharacters))
            let within = frames.filter { word.said.contains($0.time) }
            guard !text.isEmpty,
                  let pitch = quantile(within.compactMap(\.pitchST), stressPeakQuantile),
                  let level = quantile(within.map(\.level), stressPeakQuantile) else { continue }
            let duration = word.said.upperBound - word.said.lowerBound
            cues.append(WordCues(text: text, time: word.said.lowerBound + duration / 2, pitch: pitch, level: level))
        }
        guard cues.count >= minStressWords else { return nil }

        var slopes: [Double] = []
        for (index, first) in cues.enumerated() {
            for later in cues.dropFirst(index + 1) where later.time > first.time {
                slopes.append((later.pitch - first.pitch) / (later.time - first.time))
            }
        }
        let slope = min(0, max(-maxDeclinationSTPerS, median(slopes) ?? 0))
        let origin = cues[0].time
        let pitch = zScores(cues.map { $0.pitch - slope * ($0.time - origin) }, minSpread: minPitchSpreadST)
        let level = zScores(cues.map(\.level), minSpread: minLevelSpreadDB)
        let scores = cues.indices.map { (pitch[$0] + level[$0]) / 2 }
        let ranked = cues.indices.sorted { scores[$0] > scores[$1] }
        var selected: [Int] = []
        for index in ranked.prefix(maxStresses) {
            // "la", "in": shorter than the error of where a word is, so its neighbour may be the one.
            guard cues[index].text.count >= minStressLetters, scores[index] >= stressScore, min(pitch[index], level[index]) >= stressCueZ else { break }
            selected.append(index)
        }
        guard let least = selected.last, scores[least] - scores[ranked[selected.count]] >= stressSeparation else {
            return nil
        }
        return selected.sorted().map { cues[$0].text }
    }

    private static func zScores(_ values: [Double], minSpread: Double) -> [Double] {
        let count = Double(values.count)
        let mean = values.reduce(0, +) / count
        let variance = values.reduce(0) { $0 + ($1 - mean) * ($1 - mean) } / count
        let spread = max(minSpread, variance.squareRoot())
        return values.map { ($0 - mean) / spread }
    }

    private static func pitchST(_ hz: Double) -> Double { semitonesPerOctave * log2(hz) }
    private static func round(_ value: Double) -> Double { (value * 10).rounded() / 10 }

    private static func median<C: Collection>(_ values: C) -> Double? where C.Element == Double {
        quantile(values, 0.5)
    }

    private static func quantile<C: Collection>(_ values: C, _ fraction: Double) -> Double? where C.Element == Double {
        guard !values.isEmpty else { return nil }
        let sorted = values.sorted()
        let position = Double(sorted.count - 1) * fraction
        let lower = Int(position.rounded(.down)), upper = Int(position.rounded(.up))
        return sorted[lower] + (sorted[upper] - sorted[lower]) * (position - Double(lower))
    }
}
