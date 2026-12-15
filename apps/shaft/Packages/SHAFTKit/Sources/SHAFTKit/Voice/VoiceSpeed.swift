import Foundation

/// The instance's speech speed (§17): one number for every voice and device, 1 normal, kept in `range`.
public enum VoiceSpeed {
    public static let range: ClosedRange<Double> = 0.5...2
    public static let normal: Double = 1
    /// The steps the settings offer.
    public static let steps: [Double] = [0.75, 1, 1.25, 1.5, 1.75, 2]

    public static func clamped(_ speed: Double?) -> Double {
        guard let speed, speed.isFinite else { return normal }
        return min(max(speed, range.lowerBound), range.upperBound)
    }

    /// `AVSpeechUtterance.rate` for `speed`, for a system voice spoken straight by a synthesizer (read aloud, the
    /// watch, the picker's sample). Its scale is not linear: the default 0.5 is normal speech and 1 is roughly three
    /// times as fast, so speeds above 1 map onto that half and speeds below onto the slower half.
    public static func utteranceRate(_ speed: Double) -> Float {
        let speed = clamped(speed)
        let normal = 0.5, fastest = 1.0, slowest = 0.0
        let rate = speed >= 1 ? normal + (fastest - normal) * log(speed) / log(3)
                              : normal - (normal - slowest) * log(1 / speed) / log(3)
        return Float(min(max(rate, slowest), fastest))
    }

    /// "1.5×", "1×", "0.75×" (with the locale's decimal mark: "1,5×" in Italian).
    public static func label(_ speed: Double, locale: Locale = .current) -> String {
        let formatter = NumberFormatter()
        formatter.locale = locale
        formatter.minimumFractionDigits = 0
        formatter.maximumFractionDigits = 2
        formatter.minimumIntegerDigits = 1
        return (formatter.string(from: NSNumber(value: speed)) ?? "\(speed)") + "×"
    }
}
