import Foundation
#if os(iOS)
import UIKit
#endif

/// The system Settings page for the permission that stopped voice mode.
enum VoiceSystemSettings: Equatable, Sendable {
    case microphone, speechRecognition

    #if os(iOS)
    @MainActor
    #endif
    var url: URL? {
        #if os(iOS)
        URL(string: UIApplication.openSettingsURLString)
        #else
        let page = self == .microphone ? "Privacy_Microphone" : "Privacy_SpeechRecognition"
        return URL(string: "x-apple.systempreferences:com.apple.preference.security?\(page)")
        #endif
    }
}
