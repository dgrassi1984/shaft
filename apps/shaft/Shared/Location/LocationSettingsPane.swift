import CoreLocation
import SwiftUI

struct LocationSettingsPane: View {
    @Environment(LocationSharing.self) private var sharing
    @Environment(\.openURL) private var openURL
    @Environment(\.scenePhase) private var scenePhase

    var body: some View {
        Group {
            locationSection
            #if os(iOS)
            if sharing.supportsMessageLocation {
                CarSetupSection()
                    .listRowBackground(Color.elevated)
            }
            #endif
        }
        .settingsForm()
        .task(id: scenePhase) {
            if scenePhase == .active { await sharing.refresh() }
        }
    }

    private var locationSection: some View {
        Section {
            Toggle("Share my location", isOn: Binding(get: { sharing.isEnabled }, set: sharing.setEnabled))
                .disabled(!sharing.isEnabled &&
                          (sharing.isUnsupported || sharing.deletionPending || sharing.instances == nil))
            #if os(iOS)
            if sharing.supportsMessageLocation {
                Toggle("Send with my messages", isOn: Binding(get: { sharing.sendWithMessages },
                                                               set: sharing.setSendWithMessages))
                Text("Send your current location when you message an instance with location access.")
                    .foregroundStyle(Color.textSecondary)
                if sharing.arrivalDetection != .on {
                    Text(String(localized: "Arrival reminders can’t fire on time.", table: "ArrivalDetection"))
                        .foregroundStyle(Color.warning)
                }
            }
            #endif
            if sharing.isForgetting {
                ProgressView("Deleting shared location…")
            } else if sharing.deletionPending {
                if let error = sharing.forgetError {
                    Text("Could not delete shared location. \(error)").foregroundStyle(Color.warning)
                } else {
                    Text("Deletion of shared location is pending.")
                }
                Button("Retry deletion") { sharing.forget() }
            }
            if sharing.isUnsupported {
                Text("This server does not support location yet: update it.")
            } else {
                LabeledContent("Location permission", value: authorization)
                if sharing.isEnabled { LocationPermissionHelp() }
                if let error = sharing.lastError {
                    Text(error).foregroundStyle(Color.warning)
                } else if let time = sharing.lastSentAt {
                    LabeledContent("Last sent", value: time.formatted(date: .omitted, time: .shortened))
                }
                LoadWarnings(sharing.loadError) { await sharing.refresh() }
                if let instances = sharing.instances {
                    if !instances.isEmpty {
                        LabeledContent("Instances with access", value: instances.formatted())
                    } else if sharing.loadError == nil {
                        Text("No instance sees it yet: switch it on in an instance's Access settings")
                            .foregroundStyle(Color.textSecondary)
                    }
                } else if sharing.loadError == nil && !sharing.deletionPending {
                    LoadPending("Checking server…")
                }
            }
        } header: {
            Text("Location")
        } footer: {
            Text(footer).foregroundStyle(Color.textSecondary)
        }
        .listRowBackground(Color.elevated)
    }

    private var footer: LocalizedStringKey {
        #if os(iOS)
        if sharing.supportsMessageLocation {
            "Share my location sends the places you arrive at and leave, and larger moves, in the background. Only instances you switch on in their Access settings see it. Turning background sharing off requests deletion of your location history."
        } else {
            "Your iPhone sends the places you arrive at and leave, and larger moves, to your SHAFT server. Only instances you switch on in their Access settings see it. Turning this off stops sharing and requests deletion of your location history."
        }
        #else
        "This Mac sends where it is when it moves a good distance to your SHAFT server. Only instances you switch on in their Access settings see it. Turning this off stops sharing and requests deletion of your location history."
        #endif
    }

    private var authorization: String {
        switch sharing.authorization {
        case .notDetermined: String(localized: "Not requested")
        case .restricted: String(localized: "Restricted")
        case .denied: String(localized: "Denied")
        #if os(iOS)
        case .authorizedWhenInUse: String(localized: "When In Use")
        #endif
        #if os(iOS)
        case .authorizedAlways: String(localized: "Always")
        #else
        case .authorizedAlways: String(localized: "Allowed")
        #endif
        @unknown default: String(localized: "Unknown")
        }
    }
}

#if os(iOS)
struct CarSetupSection: View {
    @Environment(LocationSharing.self) private var sharing
    @Environment(\.openURL) private var openURL
    var offersSharing = false

    static var title: String { String(localized: "In the car", table: "CarSetup") }

    var body: some View {
        Section {
            Text(String(localized: "With Share my location on, this automation lets SHAFT fire reminders when CarPlay connects.",
                        table: "CarSetup"))
            if offersSharing && !sharing.isEnabled && !sharing.deletionPending && !sharing.isUnsupported {
                Button(String(localized: "Turn on Share my location", table: "CarSetup")) { sharing.setEnabled(true) }
            }
            VStack(alignment: .leading, spacing: Design.Space.s8) {
                Text(String(localized: "1. In Shortcuts, tap +, then Edit, and add the SHAFT action “I got in the car”.", table: "CarSetup"))
                Text(String(localized: "2. Tap the search field, then Automation, and choose CarPlay, Connects.", table: "CarSetup"))
                Text(String(localized: "3. Tap Info, then Privacy, and check that Allow Running When Locked is on.", table: "CarSetup"))
                Text(String(localized: "On iOS 26, use the Automation tab instead: CarPlay, Connects, Run Immediately, then the SHAFT action.", table: "CarSetup"))
            }
            Button(String(localized: "Open Shortcuts", table: "CarSetup")) {
                if let url = URL(string: "shortcuts://") { openURL(url) }
            }
            if let car = sharing.car {
                let date = car.at.formatted(date: .abbreviated, time: .shortened)
                Text(String(localized: "Last seen: \(date)", table: "CarSetup"))
            } else {
                Text(String(localized: "Not seen in the last 24 hours", table: "CarSetup"))
            }
        } header: {
            Text(Self.title)
        } footer: {
            Text(String(localized: "To see reminders in the car, turn on Show in CarPlay in Settings › Notifications › SHAFT.",
                        table: "CarSetup"))
        }
    }
}

extension LocationSharing {
    static var arrivalWarningTitle: String {
        String(localized: "Your iPhone can't tell when you arrive", table: "ArrivalDetection")
    }

    var arrivalWarningMessage: String {
        if !isEnabled {
            return String(localized: "Turn on Share my location to get arrival reminders on time.",
                          table: "ArrivalDetection")
        }
        return String(localized: "Allow Always location access to get arrival reminders on time.",
                      table: "ArrivalDetection")
    }

    var arrivalFixTitle: String {
        arrivalFixNeedsSettings
            ? String(localized: "Open Settings", table: "ArrivalDetection")
            : String(localized: "Turn On", table: "ArrivalDetection")
    }
}
#endif

/// What this device's sharing still needs from the system's location permission, with the way to its settings: the
/// permission not asked (a button that asks), refused or restricted, or (on the iPhone) granted only while the app is
/// in use. Nothing once the permission is enough.
struct LocationPermissionHelp: View {
    @Environment(LocationSharing.self) private var sharing
    @Environment(\.openURL) private var openURL

    var body: some View {
        if sharing.authorization == .notDetermined {
            Button("Allow location access") { sharing.askPermission() }
        } else if let message {
            Text(message).foregroundStyle(sharing.permissionDenied ? Color.warning : Color.textSecondary)
            Button(openTitle) { if let url = LocationSharing.settingsURL { openURL(url) } }
        }
    }

    private var message: LocalizedStringKey? {
        if sharing.permissionDenied {
            #if os(iOS)
            return "SHAFT may not use your location: allow it in Settings › SHAFT › Location (Always)."
            #else
            return "SHAFT may not use this Mac's location: allow it in System Settings › Privacy & Security › Location Services."
            #endif
        }
        if sharing.whenInUseOnly {
            return "Choose Always in Settings to share your location in the background."
        }
        return nil
    }

    private var openTitle: LocalizedStringKey {
        #if os(iOS)
        "Open Settings"
        #else
        "Open System Settings"
        #endif
    }
}
