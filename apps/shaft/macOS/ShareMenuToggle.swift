import AppKit
import SwiftUI

struct ShareMenuToggle: View {
    private let menu = ShareMenu.shared

    static var explanation: Text {
        Text("Send photos, documents, links and text from other apps to an instance.", tableName: "ShareMenu")
    }

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            if menu.state == .notRegistered {
                Text("The SHAFT Share extension is not registered on this Mac.", tableName: "ShareMenu")
                    .foregroundStyle(Color.textSecondary)
            } else if menu.state != nil {
                Toggle(isOn: Binding(get: { menu.state == .on }, set: { enabled in
                    Task { await menu.setEnabled(enabled) }
                })) {
                    Text("Show SHAFT in the Share menu", tableName: "ShareMenu")
                }
                .toggleStyle(.switch)
                .disabled(menu.changing || !menu.canChange)
            } else if menu.problem == nil {
                ProgressView().controlSize(.small)
            }
            if !menu.canChange {
                Text("The Share menu setting cannot be changed in a development session.", tableName: "ShareMenu")
                    .foregroundStyle(Color.textSecondary)
            }
            if let problem = menu.problem {
                Text(problem).foregroundStyle(Color.warning)
            }
        }
        .task { await menu.refresh() }
        .onReceive(NotificationCenter.default.publisher(for: NSWindow.didBecomeKeyNotification)) { _ in
            Task { await menu.refresh() }
        }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            Task { await menu.refresh() }
        }
    }
}
