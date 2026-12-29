import SwiftUI

/// Records meetings and talks to instances from the wrist. The iPhone app holds the server pairing.
@main
struct SHAFTWatchApp: App {
    @Environment(\.scenePhase) private var scenePhase
    @State private var model = WatchModel()

    var body: some Scene {
        WindowGroup {
            InstanceListView()
                .environment(model)
                .task { model.activate() }
                .onChange(of: scenePhase, initial: true) { _, phase in
                    model.mailboxScene(active: phase == .active, foreground: phase != .background)
                    model.talkScene(active: phase == .active, foreground: phase != .background)
                    guard phase == .active else { return }
                    model.meetings.becameActive()
                    #if DEBUG
                    Task { await model.runDevRecordingIfAsked() }
                    #endif
                }
        }
        .backgroundTask(.watchConnectivity) { await model.receiveInBackground() }
    }
}
