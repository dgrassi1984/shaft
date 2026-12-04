import CoreLocation
import SwiftUI
import UIKit

struct LocationSettingsPane: View {
    @Environment(LocationSharing.self) private var sharing
    @Environment(\.openURL) private var openURL

    var body: some View {
        Section {
            Toggle("Share my location", isOn: Binding(get: { sharing.isEnabled }, set: sharing.setEnabled))
                .disabled(!sharing.isEnabled &&
                          (sharing.isUnsupported || sharing.deletionPending || sharing.instances == nil))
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
                if sharing.isEnabled && sharing.authorization != .authorizedAlways {
                    Text("Choose Always in Settings to share your location in the background.")
                    Button("Open Settings") {
                        if let url = URL(string: UIApplication.openSettingsURLString) { openURL(url) }
                    }
                }
                if let error = sharing.lastError {
                    Text(error).foregroundStyle(Color.warning)
                } else if let time = sharing.lastSentAt {
                    LabeledContent("Last sent", value: time.formatted(date: .omitted, time: .shortened))
                }
                if let instances = sharing.instances {
                    if instances.isEmpty {
                        Text("No instance sees it yet: switch it on in an instance's Access settings")
                            .foregroundStyle(Color.textSecondary)
                    } else {
                        LabeledContent("Instances with access", value: instances.formatted())
                    }
                }
                if let error = sharing.loadError {
                    Text(error).foregroundStyle(Color.warning)
                    Button("Try again") { Task { await sharing.refresh() } }
                } else if sharing.instances == nil && !sharing.deletionPending {
                    ProgressView("Checking server…")
                }
            }
        } header: {
            Text("Location")
        } footer: {
            Text("Your iPhone sends the places you arrive at and leave, and larger moves, to your SHAFT server. Only instances you switch on in their Access settings see it. Turning this off stops sharing and requests deletion of your location history.")
                .foregroundStyle(Color.textSecondary)
        }
        .listRowBackground(Color.elevated)
        .settingsForm()
        .task { await sharing.refresh() }
    }

    private var authorization: String {
        switch sharing.authorization {
        case .notDetermined: String(localized: "Not requested")
        case .restricted: String(localized: "Restricted")
        case .denied: String(localized: "Denied")
        case .authorizedWhenInUse: String(localized: "When In Use")
        case .authorizedAlways: String(localized: "Always")
        @unknown default: String(localized: "Unknown")
        }
    }
}
