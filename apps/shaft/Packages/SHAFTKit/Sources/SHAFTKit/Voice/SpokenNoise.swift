import Foundation

/// What a cough, a throat cleared or a hum is written down as by a transcriber, and the words that are never one. The watch app compiles it too.
enum SpokenNoise {
    /// A letter, no vowel ("mmh"), a doubled first consonant ("mma"), or one of these.
    static let words: Set<String> = ["ah", "eh", "oh", "uh", "um", "hum", "ehm", "uhm", "em", "am", "er", "erm", "ahem",
                                     "huh", "hah", "heh", "aha", "ahm"]

    static func isNoise(_ word: String) -> Bool {
        if word.contains(where: \.isNumber) { return false }
        let letters = Array(word.folding(options: .diacriticInsensitive, locale: nil))
        guard letters.count > 1 else { return true }
        if words.contains(word) || !letters.contains(where: { "aeiouy".contains($0) }) { return true }
        return letters[0] == letters[1] && !"aeiou".contains(letters[0])
    }

    /// Words that interrupt when said alone, in either language (VoiceTurn).
    static let interrupting: Set<String> = [
        "no", "nope", "yes", "yeah", "ok", "okay", "stop", "wait", "hold", "hey", "sorry", "enough", "right", "pause", "quiet",
        "sì", "si", "basta", "fermati", "fermo", "ferma", "aspetta", "aspe", "ehi", "senti", "scusa", "scusami", "giusto",
        "esatto", "pausa", "zitto", "silenzio", "zitta"]
}
