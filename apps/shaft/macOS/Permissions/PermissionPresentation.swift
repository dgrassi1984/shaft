import Foundation

struct PermissionPresentation: Equatable {
    enum Status: Equatable {
        case notRequested, allowed, refused, restricted, unreadable, checkInSettings, unavailable, checking
        case screenNotAllowed(requested: Bool)
    }

    enum Action: Equatable {
        case allow
        case openSettings(URL)
    }

    let label: String
    let action: Action?

    init(_ status: Status, settingsURL: URL?) {
        let openSettings = settingsURL.map(Action.openSettings)
        switch status {
        case .notRequested:
            label = String(localized: "Not yet asked")
            action = .allow
        case .allowed:
            label = String(localized: "Allowed")
            action = nil
        case .refused:
            label = String(localized: "Denied")
            action = openSettings
        case .restricted:
            label = String(localized: "Restricted by macOS")
            action = openSettings
        case .unreadable:
            label = String(localized: "macOS does not tell apps")
            action = openSettings
        case .checkInSettings:
            label = String(localized: "Check in System Settings")
            action = openSettings
        case .unavailable:
            label = String(localized: "On the Mac that runs SHAFT")
            action = nil
        case .checking:
            label = String(localized: "Checking…")
            action = nil
        case .screenNotAllowed(let requested):
            label = String(localized: "Not allowed")
            action = requested ? openSettings : .allow
        }
    }

    static func privacyURL(_ page: String) -> URL? {
        URL(string: "x-apple.systempreferences:com.apple.preference.security?\(page)")
    }
}
