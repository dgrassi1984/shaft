import Foundation

public enum DictationRefinementBudget {
    /// Under load, measured refinement rose from under 1 s for 16 s of audio to 25–30 s for 110 s, plus ~6 s cold.
    private static let perAudioSecond = 0.35
    /// Matches the server worker's 60 s timeout.
    private static let cap: Duration = .seconds(60)

    public static func timeout(floor: Duration, audioSeconds: TimeInterval) -> Duration {
        let extra = Duration.seconds(perAudioSecond * max(0, audioSeconds))
        return max(floor, min(cap, floor + extra))
    }

    /// With no local words, wait for the transcription's own full budget.
    public static func sendTimeout(floor: Duration, audioSeconds: TimeInterval, hasWords: Bool) -> Duration? {
        hasWords ? timeout(floor: floor, audioSeconds: audioSeconds) : nil
    }

    /// Duration of PCM audio in the 44-byte-header WAV written by `DictationClip.wavData`.
    public static func audioSeconds(in wav: Data) -> TimeInterval {
        let bytesPerSecond = DictationClip.sampleRate * DictationClip.channels * (DictationClip.bitsPerSample / 8)
        return Double(max(0, wav.count - 44)) / Double(bytesPerSecond)
    }
}
