import AVFoundation

/// English words inside Italian speech, for the voices of this device. Apple's Italian voices say most of them, and
/// whole English sentences, well; the few they get wrong are spelled so that they come out right (#374). Only what the
/// synthesizer receives changes: the text on screen does not, and a voice of the server's does this on the server.
enum ItalianSpelling {
    /// Words Apple's Italian voices get wrong, in a spelling they say better: found by having speech recognition write
    /// down what two of them said. They already know most English words, so the list is short.
    static let italianSpelling: [String: String] = [
        "checklist": "cek list", "deploy": "diplòi", "hotspot": "ot spot", "latency": "lèitensi", "plugin": "plaghìn",
        "prompt": "pròmpt", "thread": "thred", "token": "tòken", "trigger": "trìgher", "whitelist": "uàit list",
        "wrapper": "ràpper",
    ]

    private static let normalizedSpelling = Dictionary(uniqueKeysWithValues: italianSpelling.map { key, value in
        (key.split(whereSeparator: { $0 == " " || $0 == "-" }).joined(separator: " "), value)
    })

    private static let spellingPattern = try! NSRegularExpression(
        pattern: #"(?<![\p{L}\p{M}\p{N}_])(?:"# + normalizedSpelling.keys.sorted {
            ($0.count, $0) > ($1.count, $1)
        }.map { key in
            key.split(whereSeparator: { $0 == " " || $0 == "-" })
                .map { NSRegularExpression.escapedPattern(for: String($0)) }.joined(separator: "[ -]+")
        }.joined(separator: "|") + #")(?![\p{L}\p{M}\p{N}_])"#,
        options: .caseInsensitive
    )

    static func respelled(_ text: String) -> String {
        let protected = protectedRanges(text)
        var result = text
        for match in spellingPattern.matches(in: text, range: NSRange(text.startIndex..., in: text)).reversed() {
            guard let range = Range(match.range, in: text),
                  !protected.contains(where: { $0.overlaps(range) }) else { continue }
            let key = text[range].lowercased().split(whereSeparator: { $0 == " " || $0 == "-" }).joined(separator: " ")
            if let spelling = normalizedSpelling[key] { result.replaceSubrange(range, with: spelling) }
        }
        return result
    }

    // Tokens whose punctuation or spelling is part of an address, path or file name.
    private static let technical = try! NSRegularExpression(
        pattern: #"(?:[a-z][a-z0-9+.-]*://|www\.|[\p{L}\p{N}-]+(?:\.[\p{L}\p{N}-]+)+(?=[/?#]))[^\s"“”«»<>]*|[^\s"“”«»<>() ,;!?]*[/\\@][^\s"“”«»<>() ,;!?]*|[\p{L}\p{N}_-]+(?:\.[\p{L}\p{N}_-]+)+"#,
        options: .caseInsensitive
    )

    private static func protectedRanges(_ text: String) -> [Range<String.Index>] {
        technical.matches(in: text, range: NSRange(text.startIndex..., in: text)).compactMap { match in
            guard let range = Range(match.range, in: text) else { return nil }
            var end = range.upperBound
            while end > range.lowerBound, ".,;:!?".contains(text[text.index(before: end)]) {
                end = text.index(before: end)
            }
            return range.lowerBound..<end
        }
    }
}

extension AVSpeechUtterance {
    /// `text` as `voice` says it best.
    convenience init(_ text: String, spokenBy voice: AVSpeechSynthesisVoice?) {
        let italian = voice?.language.lowercased().hasPrefix("it") == true
        self.init(string: italian ? ItalianSpelling.respelled(text) : text)
        self.voice = voice
    }
}
