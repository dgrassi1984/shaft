import Foundation

/// How long Co-work waits after the last words heard before sending a turn.
public enum SmartPause {
    public static func endDelay(for text: String, language: VoiceLanguage) -> TimeInterval {
        hangs(text, language: language) ? 4.0 : 1.2
    }

    /// The last word leaves the sentence open ("e", "quando", "per"): more is coming. Closed by the transcriber with a
    /// full stop, it is taken as meant.
    public static func hangs(_ text: String, language: VoiceLanguage) -> Bool {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let end = trimmed.last, !".?!".contains(end) else { return false }
        let hanging = language == .it ? italian : english
        return VoiceTurn.normalized(trimmed).split(separator: " ").last.map { hanging.contains($0) } == true
    }

    /// With auto-send off (Manual), only Send ends the turn.
    public static func endDelay(for text: String, language: VoiceLanguage, autoSend: Bool) -> TimeInterval? {
        autoSend ? endDelay(for: text, language: language) : nil
    }

    private static let italian: Set<Substring> = [
        "e", "ed", "o", "ma", "che", "quindi", "cioè", "perché", "poi", "tipo", "allora", "comunque", "ehm", "uhm",
        "di", "a", "da", "in", "con", "su", "per", "tra", "fra", "il", "lo", "la", "i", "gli", "le", "un", "uno",
        "una", "del", "della", "al", "alla", "nel", "nella", "sul", "mio", "tuo", "suo",
        "però", "oppure", "quando", "dove", "come", "se", "anche", "ogni", "questo", "questa", "dello", "dei", "degli",
        "delle", "allo", "ai", "agli", "alle", "dal", "dalla", "dai", "nello", "nei", "nelle", "sulla", "sui", "sulle",
        "cioe", "eh", "mmh",
    ]

    private static let english: Set<Substring> = [
        "and", "or", "but", "so", "because", "then", "like", "um", "uh", "the", "a", "an", "of", "to", "in", "on",
        "for", "with", "at", "my", "your",
        "if", "when", "where", "also", "from", "about", "this", "every", "than", "hmm",
    ]
}
