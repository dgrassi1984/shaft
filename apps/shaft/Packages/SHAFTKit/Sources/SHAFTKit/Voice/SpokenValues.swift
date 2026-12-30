import Foundation

/// Words a correction changes though they sound almost like the one corrected: numbers, days, months, times of the day, "not"
/// and names, in either language. One heard in place of another is the operator's, never a leak misheard (SpokenTimeline).
enum SpokenValues {
    static func isValue(_ word: String) -> Bool {
        let plain = word.folding(options: [.diacriticInsensitive, .caseInsensitive], locale: nil)
        if plain.count > 3, plain.hasSuffix("s"), isValue(String(plain.dropLast())) { return true }      // "two fifths"
        if plain.count > 4, plain.last == "i" || plain.last == "e", others.contains(plain.dropLast() + "o") { return true }   // "tre quarti"
        return plain.contains(where: \.isNumber) || others.contains(plain) || isNumber(plain)
            || ["esimo", "esima", "esimi", "esime", "teenth", "tieth"].contains { plain.hasSuffix($0) }
    }

    /// Written with a capital, and not the first word: a name. One flag for each word of `text` as `VoiceTurn.normalized` has
    /// them ("d'Anna" is two). A letter alone ("I") is none.
    static func names(in text: String) -> [Bool] {
        text.split { !$0.isLetter && !$0.isNumber }.enumerated().map { $0 > 0 && $1.count > 1 && $1.first?.isUppercase == true }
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
        decimo decima ultimo ultima first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth hundredth thousandth millionth billionth last quarter double doppio twice triple triplo dozen dozzina meta
        lunedi martedi mercoledi giovedi venerdi sabato domenica
        monday tuesday wednesday thursday friday saturday sunday
        gennaio febbraio marzo aprile maggio giugno luglio agosto settembre ottobre novembre dicembre
        january february march april may june july august september october november december
        ieri oggi domani dopodomani stamattina stamani stamane domattina stasera stanotte mattina mattino pomeriggio sera notte mezzogiorno mezzanotte
        yesterday today tomorrow tonight morning afternoon evening night noon midday midnight am pm
        alba tramonto dawn dusk sunrise sunset
        non mai senza niente nessun nessuno nessuna nulla mica neanche nemmeno neppure
        not never without none nothing nobody nowhere neither nor cannot t
        """.split(whereSeparator: \.isWhitespace).map(String.init))
}
