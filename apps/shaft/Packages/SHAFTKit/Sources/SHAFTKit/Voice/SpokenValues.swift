import Foundation

/// Words a correction changes though they sound almost like the one corrected: numbers, days, months, times of the day, "not"
/// and names, in either language. One heard in place of another is the operator's, never a leak misheard (SpokenTimeline).
enum SpokenValues {
    static func isValue(_ word: String) -> Bool {
        let plain = word.folding(options: [.diacriticInsensitive, .caseInsensitive], locale: nil)
        return plain.contains(where: \.isNumber) || others.contains(plain) || isNumber(plain)
            || ["esimo", "esima", "teenth", "tieth"].contains { plain.hasSuffix($0) }
    }

    /// Written with a capital where no sentence begins: a name. One flag for each word of `text` as `VoiceTurn.normalized`
    /// has them. A letter alone ("I") is none.
    static func names(in text: String) -> [Bool] {
        var begins = true, flags: [Bool] = []
        for token in text.split(whereSeparator: \.isWhitespace) {
            let word = token.drop { !$0.isLetter && !$0.isNumber }
            for part in token.split(whereSeparator: { !$0.isLetter && !$0.isNumber }) {      // "d'Anna" is two
                flags.append(part.count > 1 && part.first?.isUppercase == true && (!begins || part.startIndex > word.startIndex))
            }
            if !word.isEmpty { begins = token.last.map { ".!?…:".contains($0) } ?? false }
        }
        return flags
    }

    /// Made of number words alone, as Italian writes them together ("ventitre", "duecentotrenta"). "Un" and "una" are articles.
    static func isNumber(_ word: String) -> Bool {
        guard word != "un", word != "una" else { return false }
        let letters = Array(word)
        guard letters.count <= 60, !letters.isEmpty else { return false }
        var reached = [true] + Array(repeating: false, count: letters.count)
        for from in letters.indices where reached[from] {
            for length in 2...longest where from + length <= letters.count {
                if numbers.contains(String(letters[from..<from + length])) { reached[from + length] = true }
            }
        }
        return reached[letters.count]
    }

    private static let longest = numbers.map(\.count).max() ?? 2

    private static let numbers: Set<String> = Set("""
        zero un uno una due tre quattro cinque sei sette otto nove dieci undici dodici tredici quattordici quindici sedici
        diciassette diciotto diciannove venti vent trenta trent quaranta quarant cinquanta cinquant sessanta sessant settanta
        settant ottanta ottant novanta novant cento cent mille mila milione milioni miliardo miliardi mezzo mezza
        one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen
        nineteen twenty thirty forty fifty sixty seventy eighty ninety hundred thousand million billion half
        """.split(whereSeparator: \.isWhitespace).map(String.init))

    private static let others: Set<String> = Set("""
        primo prima secondo seconda terzo terza quarto quarta quinto quinta sesto sesta settimo settima ottavo ottava nono nona
        decimo decima ultimo ultima first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth hundredth last quarter double doppio
        lunedi martedi mercoledi giovedi venerdi sabato domenica
        monday tuesday wednesday thursday friday saturday sunday
        gennaio febbraio marzo aprile maggio giugno luglio agosto settembre ottobre novembre dicembre
        january february march april may june july august september october november december
        ieri oggi domani dopodomani stamattina stamani stasera stanotte mattina mattino pomeriggio sera notte mezzogiorno mezzanotte
        yesterday today tomorrow tonight morning afternoon evening night noon midday midnight am pm
        non mai senza niente nessuno nessuna nulla mica neanche nemmeno neppure
        not never without none nothing nobody neither nor cannot t
        """.split(whereSeparator: \.isWhitespace).map(String.init))
}
