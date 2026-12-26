import Foundation
import Testing

struct PermissionPresentationTests {
    @Test func refusedVoicePermissionsOpenTheirOwnPages() throws {
        let speech = try #require(VoiceSystemSettings.speechRecognition.url)
        let microphone = try #require(VoiceSystemSettings.microphone.url)
        #expect(speech.query == "Privacy_SpeechRecognition")
        #expect(microphone.query == "Privacy_Microphone")
        #expect(PermissionPresentation(.refused, settingsURL: speech).action == .openSettings(speech))
        #expect(PermissionPresentation(.refused, settingsURL: microphone).action == .openSettings(microphone))
    }

    @Test func onlyAnUnaskedPermissionOffersToAsk() throws {
        let settings = try #require(PermissionPresentation.privacyURL("Privacy_Reminders"))
        #expect(PermissionPresentation(.notRequested, settingsURL: settings).action == .allow)
        #expect(PermissionPresentation(.allowed, settingsURL: settings).action == nil)
        #expect(PermissionPresentation(.restricted, settingsURL: settings).action == .openSettings(settings))
        #expect(PermissionPresentation(.checking, settingsURL: settings).action == nil)
        #expect(PermissionPresentation(.unavailable, settingsURL: settings).action == nil)
    }

    @Test func unreadablePermissionsPointToSettingsWithoutClaimingAStatus() throws {
        let settings = try #require(PermissionPresentation.privacyURL("Privacy_LocalNetwork"))
        let unreadable = PermissionPresentation(.unreadable, settingsURL: settings)
        let check = PermissionPresentation(.checkInSettings, settingsURL: settings)
        #expect(unreadable.label == String(localized: "macOS does not tell apps"))
        #expect(check.label == String(localized: "Check in System Settings"))
        #expect(unreadable.action == .openSettings(settings))
        #expect(check.action == .openSettings(settings))
    }

    @Test func screenAccessUsesSettingsAfterSHAFTAsks() throws {
        let settings = try #require(PermissionPresentation.privacyURL("Privacy_ScreenCapture"))
        let before = PermissionPresentation(.screenNotAllowed(requested: false), settingsURL: settings)
        let after = PermissionPresentation(.screenNotAllowed(requested: true), settingsURL: settings)
        #expect(before.label == after.label)
        #expect(before.action == .allow)
        #expect(after.action == .openSettings(settings))
    }
}
