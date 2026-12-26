import AppKit
import SHAFTKit
import SwiftUI

struct PermissionsPane: View {
    let serverIsHere: Bool?
    @Environment(AppModel.self) private var model
    @Environment(LocationSharing.self) private var location

    var body: some View {
        MacPermissionRows(permissions: MacPermission.allCases, app: model, location: location, serverIsHere: serverIsHere)
            .settingsForm()
    }
}

struct MacPermissionRows: View {
    let permissions: [MacPermission]
    var app: AppModel? = nil
    var location: LocationSharing? = nil
    var serverIsHere: Bool? = nil
    @Environment(\.openURL) private var openURL
    @State private var model = MacPermissions()
    @State private var activation = 0

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s12) {
            ForEach(permissions) { permission in
                row(permission)
            }
        }
        .task(id: serverIsHere) {
            while !Task.isCancelled {
                refresh()
                do { try await Task.sleep(for: .seconds(1)) } catch { return }
            }
        }
        .task(id: activation) {
            guard permissions.contains(.notifications), let app else { return }
            while !Task.isCancelled {
                await app.refreshNotificationAuthorization()
                do { try await Task.sleep(for: .seconds(1)) } catch { return }
            }
        }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            refresh()
            activation += 1
        }
    }

    private func refresh() {
        model.refresh(permissions, location: location, serverIsHere: serverIsHere)
    }

    private func row(_ permission: MacPermission) -> some View {
        let presentation = model.presentation(for: permission, notifications: app?.notificationAuthorization)
        return VStack(alignment: .leading, spacing: Design.Space.s4) {
            Text(permission.name).font(.headline)
            Text(permission.detail).font(.footnote).foregroundStyle(Color.textSecondary)
            if permission == .systemAudio {
                AccessNote("macOS asks the first time you record an online meeting. If a meeting recording has no computer sound, this permission is usually off.")
            }
            HStack {
                Text(presentation.label).font(.callout)
                Spacer()
                switch presentation.action {
                case .allow:
                    Button("Allow…") {
                        Task { await model.request(permission, app: app, location: location, serverIsHere: serverIsHere) }
                    }
                    .disabled(model.requesting != nil)
                    .accessibilityLabel("Allow \(permission.name)")
                case .openSettings(let url):
                    Button("Open System Settings") { openURL(url) }
                        .accessibilityLabel("Open System Settings for \(permission.name)")
                case nil:
                    EmptyView()
                }
            }
            .buttonStyle(.bordered)
        }
    }
}
