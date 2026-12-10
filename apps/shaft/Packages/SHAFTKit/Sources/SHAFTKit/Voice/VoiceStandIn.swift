import AVFoundation

/// The closest installed voice to an instance's voice that is not on this device: the same voice at another quality,
/// else the best voice of the same locale (an en-GB voice stands in for an en-GB one, never the language's en-US
/// default). Eloquence voices and Siri voices (which third-party apps cannot reliably speak with) never stand in.
enum VoiceStandIn {
    /// The locale an Apple voice identifier names (`com.apple.voice.premium.en-GB.Malcolm` → `en-GB`), or nil.
    static func locale(of identifier: String) -> String? {
        identifier.split(whereSeparator: { $0 == "." || $0 == "_" }).first(where: {
            $0.wholeMatch(of: /[a-z]{2,3}-(?:[A-Za-z]{4}-)?(?:[A-Z]{2}|[0-9]{3})/) != nil
        }).map(String.init)
    }

    /// Choose from the installed voice report, which already excludes novelty voices.
    static func choose(identifier: String, installed: [VoicesResponse.AvailableVoice]) -> VoicesResponse.AvailableVoice? {
        guard let voice = identifier.split(separator: ".").last, let locale = locale(of: identifier) else { return nil }

        let quality = ["premium": 0, "enhanced": 1, "default": 2]
        let candidates = installed.compactMap { candidate -> (Int, Int, VoicesResponse.AvailableVoice)? in
            guard candidate.language == locale, candidate.identifier != identifier else { return nil }
            let sameVoice = candidate.identifier.split(separator: ".").last == voice
            guard sameVoice || !(candidate.identifier.hasPrefix("com.apple.eloquence.")
                                 || candidate.identifier.contains(".siri_")) else { return nil }
            return (sameVoice ? 0 : 1, quality[candidate.quality] ?? 2, candidate)
        }
        return candidates.min {
            ($0.0, $0.1, $0.2.name, $0.2.identifier) < ($1.0, $1.1, $1.2.name, $1.2.identifier)
        }?.2
    }

    /// The best installed voice of a language, for a voice of the server's while the server cannot speak.
    static func best(_ language: VoiceLanguage) async -> AVSpeechSynthesisVoice? {
        let order = ["premium": 0, "enhanced": 1, "default": 2]
        let voices = await InstalledVoices.report().filter {
            $0.language.hasPrefix(language.rawValue) && !$0.identifier.hasPrefix("com.apple.eloquence.")
                && !$0.identifier.contains(".siri_")
        }
        let best = voices.min { (order[$0.quality] ?? 3, $0.name) < (order[$1.quality] ?? 3, $1.name) }
        return best.flatMap { AVSpeechSynthesisVoice(identifier: $0.identifier) }
            ?? AVSpeechSynthesisVoice(language: language.bcp47)
    }

    /// Look up the closest installed voice without enumerating voices on the main thread.
    static func resolve(identifier: String) async -> VoicesResponse.AvailableVoice? {
        let installed = await InstalledVoices.report()
        return choose(identifier: identifier, installed: installed)
    }
}
