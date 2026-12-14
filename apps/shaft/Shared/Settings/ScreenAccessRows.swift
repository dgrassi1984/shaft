#if os(macOS)
import AppKit
import SHAFTKit
import SwiftUI

struct ScreenAccessRows: View {
    let instance: String
    let screen: AccessResponse.Screen
    let setGrant: (AccessGrant, (() -> Void)?) -> Void
    @State private var confirming = false
    @State private var bundle = ""
    @State private var apps: [RunningApp] = []

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            Toggle(isOn: Binding(get: { screen.on }, set: { on in
                if on { confirming = true }
                else { setGrant(.screen(on: false), nil) }
            })) {
                Label("Look at my screen", systemImage: "rectangle.dashed.badge.record")
            }
            .toggleStyle(.switch)
            AccessNote("When you ask, it sees the window in front or the whole screen of your Mac. It never clicks or types.")
        }
        .alert("Let \(instance) look at your screen?", isPresented: $confirming) {
            Button("Cancel", role: .cancel) {}
            Button("Allow") { setGrant(.screen(on: true), nil) }
        } message: {
            Text("When you ask, it sees whatever the window or the screen shows, including mail and messages. "
                 + "The image goes to the model's provider. Apps you add to Never these apps are left out.")
        }
        if screen.on {
            Toggle("Also when it works on its own", isOn: Binding(get: { screen.alone }, set: {
                setGrant(.screenAlone(on: $0), nil)
            }))
            .toggleStyle(.switch)
            VStack(alignment: .leading, spacing: Design.Space.s8) {
                Text("Never these apps").font(.headline)
                ForEach(screen.never, id: \.self) { id in
                    let name = apps.first { $0.id == id }?.name ?? id
                    HStack {
                        Text(name)
                        Spacer()
                        Button("Remove", role: .destructive) {
                            setGrant(.screenNever(id, action: "revoke"), nil)
                        }
                        .buttonStyle(.borderless)
                        .accessibilityLabel("Remove \(name)")
                    }
                }
                HStack {
                    Picker("Add an app", selection: $bundle) {
                        Text("Choose an app").tag("")
                        ForEach(apps.filter { !screen.never.contains($0.id) }) { app in
                            Text(app.name).tag(app.id)
                        }
                    }
                    Button("Add") { setGrant(.screenNever(bundle)) { bundle = "" } }
                        .buttonStyle(.borderless)
                        .disabled(bundle.isEmpty)
                }
            }
            .onAppear(perform: refreshApps)
            .onReceive(NSWorkspace.shared.notificationCenter.publisher(for: NSWorkspace.didLaunchApplicationNotification)) { _ in
                refreshApps()
            }
            .onReceive(NSWorkspace.shared.notificationCenter.publisher(for: NSWorkspace.didTerminateApplicationNotification)) { _ in
                refreshApps()
            }
        }
        // The Macs the server hears from now, as it knows them: what a look would reach.
        if screen.linked.isEmpty {
            AccessNote("No Mac connected: open the SHAFT app on the Mac you work on.")
        } else {
            ForEach(screen.linked, id: \.device) { mac in
                if mac.permission {
                    AccessNote("\(mac.device) is connected.")
                } else {
                    AccessNote("\(mac.device) is connected, but Screen Recording is off for SHAFT there.")
                }
            }
        }
        ScreenRecordingPermissionRows()
    }

    private func refreshApps() {
        var seen = Set<String>()
        apps = NSWorkspace.shared.runningApplications.compactMap { app in
            guard app.activationPolicy == .regular, let id = app.bundleIdentifier,
                  let name = app.localizedName, seen.insert(id).inserted else { return nil }
            return RunningApp(id: id, name: name)
        }.sorted { $0.name.localizedStandardCompare($1.name) == .orderedAscending }
        if !apps.contains(where: { $0.id == bundle }) { bundle = "" }
    }

    private struct RunningApp: Identifiable {
        let id: String
        let name: String
    }
}

struct ScreenRecordingPermissionRows: View {
    @Environment(\.openURL) private var openURL
    @State private var allowed = CGPreflightScreenCaptureAccess()

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            if allowed {
                AccessNote("This Mac lets SHAFT record the screen.")
            } else {
                AccessNote("This Mac does not let SHAFT record the screen yet: allow it, then check SHAFT in Privacy & Security › Screen & System Audio Recording.")
                HStack {
                    Button("Allow…") { _ = CGRequestScreenCaptureAccess() }
                    Button("Open System Settings") { openURL(Self.settings) }
                }
            }
        }
        .task {
            while !Task.isCancelled {
                allowed = CGPreflightScreenCaptureAccess()
                do { try await Task.sleep(for: .seconds(1)) } catch { return }
            }
        }
    }

    private static let settings = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture")!
}
#endif
