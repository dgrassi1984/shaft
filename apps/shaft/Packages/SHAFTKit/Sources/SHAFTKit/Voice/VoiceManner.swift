import Accelerate
import AVFoundation
import Foundation

/// Measurements of how the operator said a turn, sent beside its transcript (`manner`, docs/app-api.md).
public struct SpokenManner: Codable, Sendable, Equatable {
    public var phrases: [Phrase]
    /// What was different in all of it, not in one place.
    public var turn: Shift?
    /// What could not be set against the speaker's usual voice, and why: silence about it would read as "as usual".
    public var notCompared: NotCompared?
    /// How many parts were too noisy, or under another sound, to say anything of.
    public var unmeasured: Int?

    public init(phrases: [Phrase] = [], turn: Shift? = nil, notCompared: NotCompared? = nil, unmeasured: Int? = nil) {
        self.phrases = phrases
        self.turn = turn
        self.notCompared = notCompared
        self.unmeasured = unmeasured
    }

    /// The whole turn against the speaker's usual voice.
    public struct Shift: Codable, Sendable, Equatable {
        public enum Range: String, Codable, Sendable { case wider, narrower }

        public var pitch: Phrase.Pitch?
        public var pitchSt: Double?
        public var loudness: Phrase.Loudness?
        public var loudnessDb: Double?
        public var pace: Phrase.Pace?
        public var pacePct: Double?
        public var pitchRange: Range?
        public var pitchRangeSt: Double?
        public var pitchRangeUsualSt: Double?

        public init() {}

        var isEmpty: Bool { pitch == nil && loudness == nil && pace == nil && pitchRange == nil }
    }

    public struct NotCompared: Codable, Sendable, Equatable {
        /// Too little heard of this speaker yet; another microphone or level; not to be measured in this turn.
        public enum Reason: String, Codable, Sendable {
            case learning, unmeasured
            case inputChanged = "input_changed"
        }

        public var pitch: Reason?
        public var loudness: Reason?
        public var pace: Reason?
        public var pauses: Reason?

        public init(pitch: Reason? = nil, loudness: Reason? = nil, pace: Reason? = nil, pauses: Reason? = nil) {
            self.pitch = pitch
            self.loudness = loudness
            self.pace = pace
            self.pauses = pauses
        }

        var isEmpty: Bool { pitch == nil && loudness == nil && pace == nil && pauses == nil }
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
        /// This speaker's usual pause; nil when not known, or for the wait before answering, which is another thing.
        public var pauseUsualS: Double?
        public var ending: Ending?
        public var endingSt: Double?
        public var pitch: Pitch?
        public var pitchSt: Double?
        public var loudness: Loudness?
        public var loudnessDb: Double?
        public var pace: Pace?
        public var pacePct: Double?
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
    private static let reportedPauseS = 0.6          // Omit short hesitation while the usual pause is not known.
    private static let minNotablePauseS = 0.35       // However short the usual pause, less is only articulation.
    private static let notablePauseRatio = 1.8       // Report a pause that stands out from this speaker's usual one.
    private static let alwaysPauseS = 2.0            // Long for anyone.
    private static let usualPauses = 6               // Pauses heard before one is called usual.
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
    private static let notablePace = 0.30            // Ignore modest differences in letters per second.
    private static let notableTurnPace = 0.20        // Several seconds of speech tell a smaller difference.
    private static let steadyPaceS = 3.0
    private static let minPaceS = 0.8                // One drawn-out word is not a pace.
    private static let minPaceWords = 3
    private static let maxPacePct = 300.0
    private static let minPacePct = -95.0
    private static let maxLoudnessDB = 60.0
    private static let maxSemitones = 36.0
    private static let maxPauseS = 60.0
    private static let measuredShare = 0.66          // Say something of a whole turn only when most of it was measured.
    private static let widerRange = 2.0              // Pitch movement (10th to 90th percentile) against the usual one.
    private static let narrowerRange = 0.5
    private static let minComparedS = 0.6            // The voice in "va bene" is mostly its final fall: not a usual pitch or level.
    private static let minRangeS = 0.8               // Voice before the ending: less has no movement of its own.
    private static let usualRanges = 6
    private static let questionST = 3.5              // Require a stronger rise for a tentative reading.
    private static let clearerQuestionST = 5.0        // A strong, clean rise can support a medium-confidence reading.
    private static let baselineS = 6.0               // Require several seconds of this speaker before comparing turns.
    private static let pitchBinST = 0.25             // Keep median pitch bins well below the comparison threshold.
    private static let paceBin = 0.2                 // Keep median pace bins finer than a perceptible change.
    private static let maxPace = 40.0                // Bound the pace histogram above plausible letter rates.
    private static let pauseBin = 0.02
    private static let maxUsualPauseS = 3.0          // Longer is waiting, not a way of speaking.
    private static let rememberedS = 180.0           // Voice kept in the usual values: beyond it, the older half counts half.
    private static let rememberedPauses = 100
    private static let rememberedInputs = 8          // Microphones and levels whose usual loudness is kept.
    private static let minStressWords = 3            // Need neighboring words for relative prominence.
    private static let minStressLetters = 2          // "è", "o": shorter than the error of where a word is.
    private static let sureStressLetters = 3         // Below it ("io", "la") the word must stand out alone, see `standsAlone`.
    private static let stressEdgeS = 0.02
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
        var input: Int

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

        /// Keep the usual values recent: once past `limit`, everything so far weighs half.
        mutating func fade(over limit: Int) {
            guard total > limit else { return }
            for index in bins.indices { bins[index] /= 2 }
            total = bins.reduce(0, +)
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
    /// By input: another microphone, or the same at another level, hears the same voice louder or softer.
    private var usualLevels: [Int: Histogram] = [:]
    private var usualPace = Histogram(0, MannerTracker.maxPace, step: MannerTracker.paceBin)
    private var usualPause = Histogram(0, MannerTracker.maxUsualPauseS, step: MannerTracker.pauseBin)
    private var usualRange = Histogram(0, 36, step: MannerTracker.pitchBinST)
    private var inputs: [String] = []
    private var input = 0
    private static let unknownInput = -1
    private var inputSeenAt: TimeInterval = -.infinity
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

    /// Which microphone, at which level, was hearing at `time` (`MicrophoneInput`), asked now and then: when it is another
    /// one, what was heard since the last time may be of either, so its loudness is neither compared nor learnt.
    mutating func hears(through name: String, at time: TimeInterval) {
        defer { inputSeenAt = time }
        guard !inputs.isEmpty else { inputs = [name]; return }
        guard inputs[input] != name else { return }
        if let known = inputs.firstIndex(of: name) {
            input = known
        } else {
            inputs.append(name)
            input = inputs.count - 1
        }
        for back in 0..<frameCount {
            let index = frameIndex(back: back + 1)
            guard let at = frames[index]?.time, at > inputSeenAt else { break }
            frames[index]?.input = Self.unknownInput
        }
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
                          periodicity: periodicity, background: background, input: input)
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
        let referencePause = usualPause.total >= Self.usualPauses ? usualPause.quantile(0.5) : nil
        let segments = Self.segments(words: words, text: text, range: from...to, frames: turnFrames,
                                     gapS: referencePause.map { min(Self.phraseGapS, Self.notablePause($0)) } ?? Self.phraseGapS)
        func ready(_ usual: Histogram?) -> Double? {
            guard let usual, Double(usual.total) * Self.hopS >= Self.baselineS else { return nil }
            return usual.quantile(0.5)
        }
        let referencePitch = ready(usualPitch), referencePace = ready(usualPace)
        let referenceRange = usualRange.total >= Self.usualRanges ? usualRange.quantile(0.5) : nil

        var measured: [Measured] = []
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
                  let margin = Self.median(usable.map(\.marginDB)), margin >= Self.voicedDB else { continue }
            measured.append(Measured(index: index, segment: segment, frames: usable, margin: margin,
                                     speech: excluding.contains { $0.overlaps(segment.range) } ? nil : Self.speech(segment, frames: usable)))
        }
        guard !measured.isEmpty else { return nil }

        let all = measured.flatMap(\.frames)
        let input = Self.onlyInput(all)
        let referenceLevel = input.flatMap { ready(usualLevels[$0]) }
        let turn = Self.shift(measured, of: segments.count, pitch: referencePitch, level: referenceLevel,
                              pace: referencePace, range: referenceRange)
        var phrases: [SpokenManner.Phrase] = []
        for part in measured {
            let segment = part.segment, usable = part.frames
            guard let first = usable.first, let last = usable.last else { continue }
            let high = part.margin >= Self.highDB &&
                (Self.median(usable.map { Double($0.periodicity) }) ?? 0) >= Double(Self.highPeriodicity)
            var phrase = SpokenManner.Phrase(text: segment.text, confidence: high ? .high : .medium)
            if let previous = previousSpeechEndedAt, part.index == 0 {
                let gap = (segment.words.first?.said.lowerBound ?? first.time) - previous
                if gap + Self.timeEpsilonS >= Self.reportedPauseS, gap - Self.timeEpsilonS <= Self.maxTurnPauseS {
                    phrase.pauseBeforeS = Self.round(gap)
                }
            } else if let pause = segment.pause,
                      pause + Self.timeEpsilonS >= (referencePause.map(Self.notablePause) ?? Self.reportedPauseS) {
                phrase.pauseBeforeS = min(Self.maxPauseS, Self.round(pause))
                phrase.pauseUsualS = referencePause.map(Self.round)
            }
            let change = Self.ending(usable)
            // Voice that goes on without a pitch (a creaky last syllable) most often falls: level is not said of it.
            let creaks = turnFrames.count { frame in
                frame.time > last.time && frame.time <= last.time + Self.creakS && !frame.voiced
                    && frame.marginDB >= Self.voicedDB && frame.level > last.level - Self.creakDB
            }
            if let change, abs(change) >= Self.notableST || Double(creaks) * Self.hopS < Self.minCreakS {
                phrase.ending = change >= Self.notableST ? .rising : change <= -Self.notableST ? .falling : .level
                phrase.endingSt = Self.semitones(change)
                if change >= Self.questionST, !phrase.text.contains("?") {
                    phrase.readsAs = .question
                    phrase.readsAsConfidence = high && change >= Self.clearerQuestionST ? .medium : .low
                }
            }

            // In a turn of one phrase, a difference is the turn's; in a longer one, a phrase's is what the turn's leaves.
            if segments.count > 1 {
                func stands(_ difference: Double, from whole: Double?, by notable: Double) -> Bool {
                    abs(difference) >= notable && abs(difference - (whole ?? 0)) >= notable
                }
                if let pitch = part.pitch, let referencePitch,
                   stands(pitch - referencePitch, from: turn.pitch, by: Self.notableST) {
                    phrase.pitch = pitch > referencePitch ? .higher : .lower
                    phrase.pitchSt = Self.semitones(pitch - referencePitch)
                }
                if let level = part.level, let referenceLevel,
                   stands(level - referenceLevel, from: turn.level, by: Self.notableDB) {
                    phrase.loudness = level > referenceLevel ? .louder : .softer
                    phrase.loudnessDb = Self.decibels(level - referenceLevel)
                }
                if let pace = part.speech?.pace, let referencePace,
                   stands(pace / referencePace - 1, from: turn.pace, by: Self.notablePace) {
                    phrase.pace = pace > referencePace ? .faster : .slower
                    phrase.pacePct = Self.percent(pace / referencePace - 1)
                }
            }
            if Self.onlyInput(usable) != nil { phrase.stressed = Self.stress(words: segment.words, frames: usable) }

            if phrase.pauseBeforeS != nil || phrase.ending != nil || phrase.pitch != nil || phrase.loudness != nil ||
                phrase.pace != nil || phrase.stressed != nil {
                phrases.append(phrase)
            }
        }

        var notCompared = SpokenManner.NotCompared()
        if referencePitch == nil {
            notCompared.pitch = .learning
        } else if measured.allSatisfy({ $0.pitch == nil }) {
            notCompared.pitch = .unmeasured
        }
        if referencePace == nil {
            notCompared.pace = .learning
        } else if measured.allSatisfy({ $0.speech?.pace == nil }) {
            notCompared.pace = .unmeasured
        }
        if referencePause == nil { notCompared.pauses = .learning }
        if referenceLevel == nil {
            let elsewhere = usualLevels.contains { $0.key != input && $0.value.total > 0 }
            notCompared.loudness = input == nil || elsewhere ? .inputChanged : .learning
        } else if measured.allSatisfy({ $0.level == nil }) {
            notCompared.loudness = .unmeasured
        }

        // All phrases compare with the baseline as it stood before this turn.
        learn(measured, words: words, frames: turnFrames, range: from...to, excluding: excluding)
        summarizedThrough = max(summarizedThrough, to)
        guard !phrases.isEmpty || !turn.said.isEmpty else { return nil }
        let missing = segments.count - measured.count
        return SpokenManner(phrases: phrases, turn: turn.said.isEmpty ? nil : turn.said,
                            notCompared: notCompared.isEmpty ? nil : notCompared, unmeasured: missing > 0 ? missing : nil)
    }

    /// A phrase clear enough to measure.
    private struct Measured {
        var index: Int
        var segment: Segment
        var frames: [Frame]
        var margin: Double
        var speech: Speech?
        /// These are nil when it is too short to compare; the level also when the microphone changed within it.
        var pitch: Double?
        var level: Double?
        var range: Double?

        init(index: Int, segment: Segment, frames: [Frame], margin: Double, speech: Speech?) {
            self.index = index
            self.segment = segment
            self.frames = frames
            self.margin = margin
            self.speech = speech
            let pitches = frames.compactMap(\.pitchST)
            guard Double(frames.count) * MannerTracker.hopS >= MannerTracker.minComparedS else { return }
            pitch = MannerTracker.median(pitches)
            level = MannerTracker.onlyInput(frames) == nil ? nil : MannerTracker.median(frames.map(\.level))
            // Without the ending, which is told apart: its fall would make every short sentence a lively one.
            guard let end = frames.last?.time else { return }
            let body = frames.filter { $0.time < end - MannerTracker.endingS - MannerTracker.endingBodyS }.compactMap(\.pitchST)
            if Double(body.count) * MannerTracker.hopS >= MannerTracker.minRangeS,
               let low = MannerTracker.quantile(body, 0.1), let top = MannerTracker.quantile(body, 0.9) {
                range = top - low
            }
        }
    }

    /// Letters said (`MannerAlignment.weight`) and the time they took, without the pauses.
    private struct Speech {
        var letters: Double
        var seconds: Double
        var words: Int

        /// Nil when too short to tell.
        var pace: Double? {
            words >= MannerTracker.minPaceWords && seconds >= MannerTracker.minPaceS ? letters / seconds : nil
        }
    }

    private static func speech(_ segment: Segment, frames: [Frame]) -> Speech? {
        let texts = segment.words.isEmpty ? segment.text.split(whereSeparator: \.isWhitespace) : segment.words.map { $0.text[...] }
        guard let first = frames.first, let last = frames.last, !texts.isEmpty else { return nil }
        // The words of a stretch of sound follow each other, so what is between two words is a pause.
        let seconds = segment.words.isEmpty ? last.time - first.time + hopS :
            segment.words.reduce(0) { $0 + $1.said.upperBound - $1.said.lowerBound }
        guard seconds > 0 else { return nil }
        return Speech(letters: texts.reduce(0) { $0 + MannerAlignment.weight($1) }, seconds: seconds, words: texts.count)
    }

    private struct TurnShift {
        var said = SpokenManner.Shift()
        /// The differences said of the whole turn, which its phrases then do not repeat.
        var pitch: Double?
        var level: Double?
        var pace: Double?
    }

    /// What is different in the whole turn: in its middle value, and the same way in each of its phrases long enough to compare.
    private static func shift(_ parts: [Measured], of count: Int, pitch referencePitch: Double?,
                              level referenceLevel: Double?, pace referencePace: Double?, range referenceRange: Double?) -> TurnShift {
        var result = TurnShift()
        guard Double(parts.count) >= Double(count) * measuredShare else { return result }
        /// The phrases long enough to compare, when they are most of what was said: the others may have gone another way.
        func most(_ compared: [Measured]) -> [Measured]? {
            let voiced = parts.reduce(0) { $0 + $1.frames.count }, share = compared.reduce(0) { $0 + $1.frames.count }
            return !compared.isEmpty && Double(share) >= Double(voiced) * measuredShare ? compared : nil
        }
        func throughout(_ difference: Double, _ each: [Double], by notable: Double) -> Bool {
            abs(difference) >= notable && each.allSatisfy { $0 * difference > 0 && abs($0) >= notable / 2 }
        }
        if let referencePitch, let compared = most(parts.filter { $0.pitch != nil }),
           let pitch = median(compared.flatMap(\.frames).compactMap(\.pitchST)) {
            let difference = pitch - referencePitch
            if throughout(difference, compared.compactMap(\.pitch).map { $0 - referencePitch }, by: notableST) {
                result.pitch = difference
                result.said.pitch = difference > 0 ? .higher : .lower
                result.said.pitchSt = semitones(difference)
            }
        }
        if let referenceLevel, let compared = most(parts.filter { $0.level != nil }),
           let level = median(compared.flatMap(\.frames).map(\.level)) {
            let difference = level - referenceLevel
            if throughout(difference, compared.compactMap(\.level).map { $0 - referenceLevel }, by: notableDB) {
                result.level = difference
                result.said.loudness = difference > 0 ? .louder : .softer
                result.said.loudnessDb = decibels(difference)
            }
        }
        if let referencePace, let speech = most(parts.filter { $0.speech?.pace != nil })?.compactMap(\.speech) {
            let seconds = speech.reduce(0) { $0 + $1.seconds }
            let difference = speech.reduce(0) { $0 + $1.letters } / seconds / referencePace - 1
            let notable = seconds >= steadyPaceS ? notableTurnPace : notablePace
            if throughout(difference, speech.compactMap(\.pace).map { $0 / referencePace - 1 }, by: notable) {
                result.pace = difference
                result.said.pace = difference > 0 ? .faster : .slower
                result.said.pacePct = percent(difference)
            }
        }
        if let referenceRange, let range = median(parts.compactMap(\.range)), abs(range - referenceRange) >= notableST,
           range >= referenceRange * widerRange || range <= referenceRange * narrowerRange {
            result.said.pitchRange = range > referenceRange ? .wider : .narrower
            result.said.pitchRangeSt = round(range)
            result.said.pitchRangeUsualSt = round(referenceRange)
        }
        return result
    }

    private mutating func learn(_ parts: [Measured], words: [TranscriptEvent.Word], frames: [Frame],
                                range: ClosedRange<TimeInterval>, excluding: [ClosedRange<TimeInterval>]) {
        for part in parts {
            var fresh = 0
            for frame in part.frames where frame.time > summarizedThrough {
                guard let pitch = frame.pitchST else { continue }
                usualPitch.add(pitch)
                if frame.input != Self.unknownInput {
                    usualLevels[frame.input, default: Histogram(Self.floorDB, 0, step: Self.levelBinDB)].add(frame.level)
                }
                fresh += 1
            }
            guard fresh > 0, part.segment.range.lowerBound >= summarizedThrough else { continue }
            if let pace = part.speech?.pace { usualPace.add(pace, count: fresh) }
            if let range = part.range { usualRange.add(range) }
        }
        for (previous, next) in zip(words, words.dropFirst()) {
            let from = previous.said.upperBound, to = next.said.lowerBound
            guard to - from >= MannerAlignment.pauseS, to - from <= Self.maxUsualPauseS, from >= summarizedThrough,
                  range.contains(from), range.contains(to), !excluding.contains(where: { $0.overlaps(from...to) }),
                  Self.quietGap(from...to, frames: frames) else { continue }
            usualPause.add(to - from)
        }
        let limit = Int(Self.rememberedS / Self.hopS)
        usualPitch.fade(over: limit)
        usualPace.fade(over: limit)
        for key in usualLevels.keys { usualLevels[key]?.fade(over: limit) }
        usualPause.fade(over: Self.rememberedPauses)
        usualRange.fade(over: Self.rememberedPauses)
        while usualLevels.count > Self.rememberedInputs,
              let least = usualLevels.filter({ $0.key != input }).min(by: { $0.value.total < $1.value.total })?.key {
            usualLevels[least] = nil
        }
    }

    /// The input all of these were heard through; nil when it changed, or may have, among them.
    private static func onlyInput(_ frames: [Frame]) -> Int? {
        guard let first = frames.first?.input, first != unknownInput, frames.allSatisfy({ $0.input == first }) else { return nil }
        return first
    }

    /// From how long a pause stands out for someone who usually pauses `usual`.
    private static func notablePause(_ usual: Double) -> Double {
        min(alwaysPauseS, max(minNotablePauseS, usual * notablePauseRatio))
    }

    /// Within what the server takes (supervisor/manner.py): one number outside it would cost the whole note.
    private static func percent(_ share: Double) -> Double { min(maxPacePct, max(minPacePct, (share * 100).rounded())) }
    static func semitones(_ value: Double) -> Double { min(maxSemitones, max(-maxSemitones, round(value))) }
    private static func decibels(_ value: Double) -> Double { min(maxLoudnessDB, max(-maxLoudnessDB, round(value))) }

    /// What a summary made on a copy of this learnt of the speaker's usual voice.
    mutating func learn(from copy: MannerTracker) {
        usualPitch = copy.usualPitch
        usualLevels = copy.usualLevels
        usualPace = copy.usualPace
        usualPause = copy.usualPause
        usualRange = copy.usualRange
        summarizedThrough = copy.summarizedThrough
    }

    mutating func reset() { self = Self() }

    private static func segments(words: [TranscriptEvent.Word], text: String, range: ClosedRange<TimeInterval>,
                                 frames: [Frame], gapS: Double) -> [Segment] {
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
            let silence = gap + timeEpsilonS >= gapS &&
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
        var said: ClosedRange<TimeInterval>
        /// When it was loudest.
        var peak: TimeInterval
    }

    private static func stress(words: ArraySlice<TranscriptEvent.Word>, frames: [Frame]) -> [String]? {
        guard words.count >= minStressWords else { return nil }
        var cues: [WordCues] = []
        for word in words {
            let text = word.text.trimmingCharacters(in: .whitespacesAndNewlines.union(.punctuationCharacters))
            let within = frames.filter { word.said.contains($0.time) }
            guard !text.isEmpty,
                  let pitch = quantile(within.compactMap(\.pitchST), stressPeakQuantile),
                  let level = quantile(within.map(\.level), stressPeakQuantile),
                  let peak = within.max(by: { $0.level < $1.level })?.time else { continue }
            let duration = word.said.upperBound - word.said.lowerBound
            cues.append(WordCues(text: text, time: word.said.lowerBound + duration / 2, pitch: pitch, level: level,
                                 said: word.said, peak: peak))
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
            guard cues[index].text.count >= minStressLetters, scores[index] >= stressScore,
                  min(pitch[index], level[index]) >= stressCueZ,
                  cues[index].text.count >= sureStressLetters || standsAlone(index, cues, scores) else { break }
            selected.append(index)
        }
        guard let least = selected.last, scores[least] - scores[ranked[selected.count]] >= stressSeparation else {
            return nil
        }
        return selected.sorted().map { cues[$0].text }
    }

    /// "io", "la" are shorter than the error of where a word is, so a neighbour may be the one stressed. Then the sound is
    /// loudest at their common edge, or the neighbour stands out too.
    private static func standsAlone(_ index: Int, _ cues: [WordCues], _ scores: [Double]) -> Bool {
        let word = cues[index]
        if index > 0, scores[index - 1] > 0 || word.peak - word.said.lowerBound < stressEdgeS { return false }
        if index < cues.count - 1, scores[index + 1] > 0 || word.said.upperBound - word.peak < stressEdgeS { return false }
        return true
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
