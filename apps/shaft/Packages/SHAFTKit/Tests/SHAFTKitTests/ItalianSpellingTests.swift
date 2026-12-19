import AVFoundation
import Testing
@testable import SHAFTKit

struct ItalianSpellingTests {
    @Test func respellingWordsAndTechnicalTokens() {
        let cases = [
            ("deploy, DEPLOY e Deploy.", "diplòi, diplòi e diplòi."),
            ("redeploy deployed deployment deploy2 2deploy", "redeploy deployed deployment deploy2 2deploy"),
            ("deploy_now now_deploy deployNow nowDeploy", "deploy_now now_deploy deployNow nowDeploy"),
            ("https://example.com/deploy www.deploy.com example.com?deploy",
             "https://example.com/deploy www.deploy.com example.com?deploy"),
            ("deploy@example.com name@deploy.com deploy.swift foo.deploy", "deploy@example.com name@deploy.com deploy.swift foo.deploy"),
            ("/tmp/deploy ./deploy deploy/ folder/deploy C:\\deploy", "/tmp/deploy ./deploy deploy/ folder/deploy C:\\deploy"),
            ("«deploy» (deploy) deploy!", "«diplòi» (diplòi) diplòi!"),
            ("budget del team, pull request", "budget del team, pull request")
        ]
        for (text, expected) in cases {
            #expect(ItalianSpelling.respelled(text) == expected, "Input: \(text)")
        }
    }

    /// The respelling is for Italian voices only, and the utterance keeps the voice it was given.
    @Test func onlyAnItalianVoiceGetsTheRespelling() throws {
        let italian = try #require(AVSpeechSynthesisVoice(language: "it-IT"))
        let english = try #require(AVSpeechSynthesisVoice(language: "en-US"))
        let said = AVSpeechUtterance("Il deploy è nel thread.", spokenBy: italian)
        #expect(said.speechString == "Il diplòi è nel thred.")
        #expect(said.voice == italian)
        #expect(AVSpeechUtterance("Deploy the thread.", spokenBy: english).speechString == "Deploy the thread.")
        #expect(AVSpeechUtterance("Deploy", spokenBy: nil).speechString == "Deploy")
    }
}
