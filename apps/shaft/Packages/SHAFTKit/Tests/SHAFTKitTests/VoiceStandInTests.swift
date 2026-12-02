import Testing
@testable import SHAFTKit

struct VoiceStandInTests {
    private let chosen = "com.apple.voice.premium.en-GB.Malcolm"
    private let malcolm = VoicesResponse.AvailableVoice(identifier: "com.apple.voice.compact.en-GB.Malcolm",
                                                         name: "Jamie", language: "en-GB", quality: "default")
    private let daniel = VoicesResponse.AvailableVoice(identifier: "com.apple.voice.compact.en-GB.Daniel",
                                                        name: "Daniel", language: "en-GB", quality: "default")
    private let ava = VoicesResponse.AvailableVoice(identifier: "com.apple.voice.premium.en-US.Ava",
                                                     name: "Ava", language: "en-US", quality: "premium")
    private let reed = VoicesResponse.AvailableVoice(identifier: "com.apple.eloquence.en-GB.Reed",
                                                      name: "Reed", language: "en-GB", quality: "premium")

    @Test("CarPlay spoke en-US instead of the instance's en-GB voice (2026-12-02). the compact version of the chosen voice wins")
    func sameVoiceWins() {
        #expect(VoiceStandIn.choose(identifier: chosen, installed: [daniel, malcolm]) == malcolm)
    }

    @Test("CarPlay spoke en-US instead of the instance's en-GB voice (2026-12-02). Daniel wins over Eloquence and en-US")
    func sameLocaleWins() {
        let eloquence = ["Reed", "Rocko", "Sandy", "Shelley"].map {
            VoicesResponse.AvailableVoice(identifier: "com.apple.eloquence.en-GB.\($0)",
                                          name: $0, language: "en-GB", quality: "premium")
        }
        let arthur = VoicesResponse.AvailableVoice(identifier: "com.apple.ttsbundle.siri_Arthur_en-GB_compact",
                                                   name: "Arthur", language: "en-GB", quality: "default")
        #expect(VoiceStandIn.choose(identifier: chosen, installed: eloquence + [ava, arthur, daniel]) == daniel)
    }

    @Test("CarPlay spoke en-US instead of the instance's en-GB voice (2026-12-02). An underscore-delimited Siri locale selects Daniel")
    func underscoreDelimitedLocaleSelectsDaniel() {
        let siri = "com.apple.ttsbundle.siri_Arthur_en-GB_compact"
        #expect(VoiceStandIn.choose(identifier: siri, installed: [daniel, ava]) == daniel)
        #expect(VoiceStandIn.locale(of: siri) == "en-GB")
        #expect(VoiceStandIn.locale(of: chosen) == "en-GB")
        #expect(VoiceStandIn.locale(of: "en-GB.voice") == "en-GB")
        #expect(VoiceStandIn.locale(of: "example.voice_en-GB") == "en-GB")
        #expect(VoiceStandIn.locale(of: "example.voice.does-not-exist") == nil)
    }

    @Test("CarPlay spoke en-US instead of the instance's en-GB voice (2026-12-02). no eligible en-GB voice means no stand-in")
    func noStandIn() {
        #expect(VoiceStandIn.choose(identifier: chosen, installed: [ava]) == nil)
        #expect(VoiceStandIn.choose(identifier: chosen, installed: [ava, reed]) == nil)
    }
}
