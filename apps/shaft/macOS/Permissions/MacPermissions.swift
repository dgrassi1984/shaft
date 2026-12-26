import CoreGraphics
import CoreLocation
import EventKit
import Foundation
import Observation
import SHAFTKit
import UserNotifications

enum MacPermission: CaseIterable, Identifiable {
    case notifications, microphone, speech, screen, systemAudio, location, reminders, fullDisk, localNetwork

    var id: Self { self }

    var name: String {
        switch self {
        case .notifications: String(localized: "Notifications")
        case .microphone: String(localized: "Microphone")
        case .speech: String(localized: "Speech Recognition")
        case .screen: String(localized: "Screen Recording")
        case .systemAudio: String(localized: "System Audio Recording")
        case .location: String(localized: "Location")
        case .reminders: String(localized: "Reminders")
        case .fullDisk: String(localized: "Full Disk Access")
        case .localNetwork: String(localized: "Local Network")
        }
    }

    var detail: String {
        switch self {
        case .notifications: String(localized: "SHAFT sends you alerts about replies and activity.")
        case .microphone: String(localized: "SHAFT hears you in voice mode, dictation, Co-work and meeting recordings.")
        case .speech: String(localized: "SHAFT turns what you say into text on this Mac.")
        case .screen: String(localized: "SHAFT can show your instance a window or screen when you ask.")
        case .systemAudio: String(localized: "SHAFT records sound from other apps in online meetings.")
        case .location: String(localized: "SHAFT shares where you are with the instances you choose.")
        case .reminders: String(localized: "SHAFT reads and changes the Apple Reminders lists you grant.")
        case .fullDisk: String(localized: "SHAFT can read the Signal and WhatsApp conversations you grant.")
        case .localNetwork: String(localized: "SHAFT connects to the SSH hosts you grant on your home network.")
        }
    }

    @MainActor var settingsURL: URL? {
        switch self {
        case .notifications: NotificationPermissionRow.settingsURL
        case .microphone: VoiceSystemSettings.microphone.url
        case .speech: VoiceSystemSettings.speechRecognition.url
        case .screen, .systemAudio: PermissionPresentation.privacyURL("Privacy_ScreenCapture")
        case .location: LocationSharing.settingsURL
        case .reminders: AppleRemindersPermission.settingsURL
        case .fullDisk: MessengerPermission.settingsURL
        case .localNetwork: PermissionPresentation.privacyURL("Privacy_LocalNetwork")
        }
    }
}

@MainActor
@Observable
final class MacPermissions {
    private static let screenRequestedKey = "permissions.screenRequested"

    private var statuses: [MacPermission: PermissionPresentation.Status] = [:]
    private(set) var requesting: MacPermission?

    func presentation(for permission: MacPermission, notifications: UNAuthorizationStatus?) -> PermissionPresentation {
        let status = permission == .notifications ? Self.notificationStatus(notifications) : statuses[permission] ?? .checking
        return PermissionPresentation(status, settingsURL: permission.settingsURL)
    }

    func refresh(_ permissions: [MacPermission], location: LocationSharing?, serverIsHere: Bool?) {
        for permission in permissions {
            let status: PermissionPresentation.Status
            switch permission {
            case .notifications: continue
            case .microphone: status = Self.voiceStatus(VoicePermissions.microphone())
            case .speech: status = Self.voiceStatus(VoicePermissions.speechRecognition())
            case .screen:
                status = CGPreflightScreenCaptureAccess() ? .allowed
                    : .screenNotAllowed(requested: UserDefaults.standard.bool(forKey: Self.screenRequestedKey))
            case .systemAudio, .localNetwork: status = .unreadable
            case .location:
                status = location.map { Self.locationStatus($0.systemAuthorization) } ?? .checking
            case .reminders:
                status = Self.serverStatus(serverIsHere) { Self.remindersStatus() }
            case .fullDisk:
                // The reader can check its WhatsApp archive, but that cannot establish this app's Full Disk Access.
                status = Self.serverStatus(serverIsHere) { .checkInSettings }
            }
            if statuses[permission] != status { statuses[permission] = status }
        }
    }

    func request(_ permission: MacPermission, app: AppModel?, location: LocationSharing?, serverIsHere: Bool?) async {
        guard requesting == nil, presentation(for: permission, notifications: app?.notificationAuthorization).action == .allow
        else { return }
        requesting = permission
        defer {
            refresh([permission], location: location, serverIsHere: serverIsHere)
            requesting = nil
        }
        switch permission {
        case .notifications: await app?.enableNotifications()
        case .microphone: _ = await VoicePermissions.requestMicrophone()
        case .speech: _ = await VoicePermissions.requestSpeechRecognition()
        case .screen:
            UserDefaults.standard.set(true, forKey: Self.screenRequestedKey)
            _ = CGRequestScreenCaptureAccess()
        case .location: location?.requestSystemAuthorization()
        case .reminders:
            guard serverIsHere == true else { return }
            let store = EKEventStore()
            await withCheckedContinuation { (done: CheckedContinuation<Void, Never>) in
                store.requestFullAccessToReminders { @Sendable _, _ in done.resume() }
            }
            withExtendedLifetime(store) {}
        case .systemAudio, .fullDisk, .localNetwork: break
        }
    }

    private static func serverStatus(_ serverIsHere: Bool?, read: () -> PermissionPresentation.Status)
        -> PermissionPresentation.Status {
        switch serverIsHere {
        case true?: read()
        case false?: .unavailable
        case nil: .checking
        }
    }

    private static func voiceStatus(_ status: VoicePermissions.Status) -> PermissionPresentation.Status {
        switch status {
        case .granted: .allowed
        case .denied: .refused
        case .restricted: .restricted
        case .notDetermined: .notRequested
        }
    }

    private static func notificationStatus(_ status: UNAuthorizationStatus?) -> PermissionPresentation.Status {
        guard let status else { return .checking }
        switch status {
        case .authorized, .provisional: return .allowed
        case .denied: return .refused
        case .notDetermined: return .notRequested
        @unknown default: return .checkInSettings
        }
    }

    private static func locationStatus(_ status: CLAuthorizationStatus) -> PermissionPresentation.Status {
        switch status {
        case .authorizedAlways: .allowed
        case .denied: .refused
        case .restricted: .restricted
        case .notDetermined: .notRequested
        @unknown default: .checkInSettings
        }
    }

    private static func remindersStatus() -> PermissionPresentation.Status {
        switch EKEventStore.authorizationStatus(for: .reminder) {
        case .fullAccess: .allowed
        case .notDetermined: .notRequested
        case .restricted: .restricted
        case .denied, .writeOnly: .refused
        @unknown default: .checkInSettings
        }
    }
}
