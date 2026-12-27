import AppKit
import SHAFTKit
import SwiftUI

/// Share a Window… from the composer's + menu: one window of this Mac, which the instance then sees, and can point in,
/// until the operator stops.
struct ShareWindowSheet: View {
    let shared: SharedWindow
    let instance: String
    let client: APIClient
    @Environment(\.dismiss) private var dismiss
    @State private var access: AccessResponse.Screen?
    @State private var windows: [SharedWindow.Choice]?
    @State private var read = ReadState()
    @State private var grantError: String?
    @State private var allowed = CGPreflightScreenCaptureAccess()
    @State private var turningOn = false

    var body: some View {
        NavigationStack {
            Form {
                if !shared.isSupported {
                    Text("The SHAFT server must be updated before a window can be shared.")
                        .foregroundStyle(Color.textSecondary)
                } else if !allowed {
                    ScreenRecordingPermissionRows()
                } else if let access, !access.on {
                    Section {
                        Button("Let \(instance) Look at My Screen", action: turnOn).disabled(turningOn)
                    } footer: {
                        Text("Looking at your screen is off for \(instance). When you ask, it will also see the window in front or the whole screen while no window is shared. You can turn it off in Settings → Access.")
                            .foregroundStyle(Color.textSecondary)
                    }
                } else if let windows {
                    Section {
                        if read.isEmpty(hasRows: !windows.isEmpty) {
                            Text("No window is open.").foregroundStyle(Color.textSecondary)
                        }
                        ForEach(windows) { window in
                            Button { share(window) } label: { row(window) }.buttonStyle(.plain)
                        }
                    } header: {
                        Text("Windows on this desktop")
                    } footer: {
                        Text("\(instance) sees only this window, and can outline a text in it. It cannot click or type. The picture goes to the model's provider and SHAFT keeps no copy. A panel stays on screen until you press Stop.")
                            .foregroundStyle(Color.textSecondary)
                    }
                } else if read.isPending(hasRows: false) {
                    LoadPending("Loading windows…")
                }
                LoadWarnings(read.failure) { await load() }
                if let grantError { Text(grantError).foregroundStyle(Color.warning) }
            }
            .formStyle(.grouped)
            .navigationTitle("Share a Window")
            .toolbar { ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } } }
            .task(id: allowed) { await load() }
            .task {
                while !Task.isCancelled, !allowed {
                    allowed = CGPreflightScreenCaptureAccess()
                    do { try await Task.sleep(for: .seconds(1)) } catch { return }
                }
            }
        }
        .sheetFrame(minWidth: 460, minHeight: 380)
        .uxScreen("compose.share_window")
    }

    private func row(_ window: SharedWindow.Choice) -> some View {
        HStack(spacing: Design.Space.s8) {
            if let icon = NSRunningApplication(processIdentifier: window.pid)?.icon {
                Image(nsImage: icon).resizable().frame(width: 28, height: 28).accessibilityHidden(true)
            }
            VStack(alignment: .leading, spacing: 0) {
                Text(verbatim: window.title.isEmpty ? window.app : window.title).lineLimit(1)
                if !window.title.isEmpty {
                    Text(verbatim: window.app).font(.caption).foregroundStyle(Color.textSecondary)
                }
            }
            Spacer(minLength: 0)
        }
        .contentShape(Rectangle())
    }

    private func load() async {
        guard shared.isSupported, allowed else {
            access = nil
            windows = nil
            read.reset()
            return
        }
        do {
            let answer = try await client.access(instance).screen
            guard !Task.isCancelled else { return }
            guard let answer else {
                read.fail(String(localized: "The server did not report screen access."))
                return
            }
            access = answer
            let choices = answer.on ? try await SharedWindow.choices(never: Set(answer.never)) : nil
            guard !Task.isCancelled else { return }
            windows = choices
            read.succeed()
        } catch {
            if !Task.isCancelled { read.fail(error) }
        }
    }

    private func turnOn() {
        turningOn = true
        grantError = nil
        Task {
            defer { turningOn = false }
            do {
                access = try await client.grantAccess(instance, .screen(on: true)).screen
                await load()
            } catch {
                grantError = APIError.from(error)?.message
            }
        }
    }

    private func share(_ window: SharedWindow.Choice) {
        shared.start(window, with: instance)
        dismiss()
    }
}
