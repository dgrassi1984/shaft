import Foundation

/// How long Co-work waits after the last words heard before sending a turn.
public enum SmartPause {
    public static func endDelay(for text: String, language: VoiceLanguage) -> TimeInterval {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let end = trimmed.last, !".?!".contains(end) else { return 1.2 }
        let words = VoiceTurn.normalized(trimmed).split(separator: " ")
        let hanging = language == .it ? italian : english
        return words.last.map { hanging.contains($0) } == true ? 4.0 : 1.2
    }

    /// With auto-send off (Manual), only Send ends the turn.
    public static func endDelay(for text: String, language: VoiceLanguage, autoSend: Bool) -> TimeInterval? {
        autoSend ? endDelay(for: text, language: language) : nil
    }

    private static let italian: Set<Substring> = [
        "e", "ed", "o", "ma", "che", "quindi", "cioè", "perché", "poi", "tipo", "allora", "comunque", "ehm", "uhm",
        "di", "a", "da", "in", "con", "su", "per", "tra", "fra", "il", "lo", "la", "i", "gli", "le", "un", "uno",
        "una", "del", "della", "al", "alla", "nel", "nella", "sul", "mio", "tuo", "suo",
    ]

    private static let english: Set<Substring> = [
        "and", "or", "but", "so", "because", "then", "like", "um", "uh", "the", "a", "an", "of", "to", "in", "on",
        "for", "with", "at", "my", "your",
    ]
}
