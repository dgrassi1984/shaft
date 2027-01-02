import Foundation
import Observation
import SHAFTKit
import SwiftUI

extension MacCommandHost {
    /// Follows the paired, non-demo session's client across pairings, even while the main window is closed.
    func observe(_ model: AppModel) {
        let client = withObservationTracking {
            guard let session = model.session, session.isPaired, !session.isDemo else { return nil as APIClient? }
            return session.store?.client
        } onChange: { [weak self, weak model] in
            Task { @MainActor in
                if let model { self?.observe(model) }
            }
        }
        observe(client)
    }
}

extension MacCommandHost.Configuration {
    /// A dev run (`SHAFT_DEV_DIR`) keeps its record and history in that folder, never the operator's Keychain.
    @MainActor static func app() -> Self {
        #if DEBUG
        if let folder = MacDevSession.directory { return .dev(folder) }
        #endif
        return .live()
    }
}

/// Menu bar status and kill switch while this Mac allows remote commands.
struct MacCommandsMenuItems: View {
    let host: MacCommandHost

    var body: some View {
        if host.isOn || !host.running.isEmpty {
            Divider()
            Text(statusLabel)
            Button("Stop Commands and Turn Off") {
                Task { await host.stopEverything() }
            }
        }
    }

    private var statusLabel: LocalizedStringKey {
        let count = host.running.count
        if count == 1 { return "1 command running" }
        if count > 1 { return "\(count) commands running" }
        return "Commands allowed on this Mac"
    }
}
