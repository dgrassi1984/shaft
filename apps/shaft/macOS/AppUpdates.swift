import Combine
import Foundation
import Sparkle
import SwiftUI

/// The Developer ID app checks hourly when enabled and offers scheduled updates in the sidebar,
/// with Sparkle's dialog too when the app was just opened or the Mac has been idle, unless the operator is speaking.
/// The app menu checks by hand. Sparkle handles the dialog and installs only when the operator chooses.
@MainActor
final class AppUpdates: NSObject, ObservableObject, @preconcurrency SPUStandardUserDriverDelegate,
                        SPUUpdaterDelegate {
    let feed: UpdateFeed
    /// Sparkle can start a check or bring its current update into focus.
    @Published private(set) var canCheck = false
    @Published private(set) var automaticallyChecks = false
    @Published private(set) var ready: String?
    /// The operator is speaking to the Mac (Talk, dictation, Co-work, a meeting being recorded): no keys are touched
    /// then, which Sparkle takes for an idle Mac.
    var speaking: @MainActor () -> Bool = { false }
    private var controller: SPUStandardUpdaterController?
    private var reminder = UpdateReminder()
    private var watching: Set<AnyCancellable> = []

    init(info: [String: Any]? = Bundle.main.infoDictionary) {
        feed = UpdateFeed.availability(info: info)
        super.init()
        guard case .on = feed else { return }
        let controller = SPUStandardUpdaterController(startingUpdater: false, updaterDelegate: self,
                                                      userDriverDelegate: self)
        self.controller = controller
        controller.updater.publisher(for: \.canCheckForUpdates)
            .receive(on: DispatchQueue.main)
            .sink { [weak self] can in self?.canCheck = can }
            .store(in: &watching)
        controller.updater.publisher(for: \.automaticallyChecksForUpdates)
            .receive(on: DispatchQueue.main)
            .sink { [weak self] on in self?.automaticallyChecks = on }
            .store(in: &watching)
        controller.startUpdater()
    }

    /// The build updates itself (the menu item and the Settings rows act).
    var available: Bool { controller != nil }

    func checkNow() {
        controller?.checkForUpdates(nil)
    }

    func setAutomaticallyChecks(_ on: Bool) {
        controller?.updater.automaticallyChecksForUpdates = on
    }

    var supportsGentleScheduledUpdateReminders: Bool { true }

    func standardUserDriverShouldHandleShowingScheduledUpdate(_ update: SUAppcastItem,
                                                             andInImmediateFocus immediateFocus: Bool) -> Bool {
        opensDialog(immediateFocus: immediateFocus)
    }

    /// Whether an update found by itself opens the dialog: right after the app opens, or on an idle Mac. Otherwise it would
    /// come up behind, or over what is being done. The sidebar row is there either way, and opens it.
    func opensDialog(immediateFocus: Bool) -> Bool { immediateFocus && !speaking() }

    func standardUserDriverWillHandleShowingUpdate(_ handleShowingUpdate: Bool, forUpdate update: SUAppcastItem,
                                                   state: SPUUserUpdateState) {
        reminder.found(update.displayVersionString, userInitiated: state.userInitiated)
        if ready != reminder.ready { ready = reminder.ready }
    }

    func updater(_ updater: SPUUpdater, userDidMake choice: SPUUserUpdateChoice, forUpdate update: SUAppcastItem,
                 state: SPUUserUpdateState) {
        // Choosing Install starts the download. Wait until Sparkle reaches installation.
        switch choice {
        case .skip: reminder.record(.skip)
        case .dismiss: reminder.record(.dismiss)
        case .install: break
        @unknown default: break
        }
    }

    func updater(_ updater: SPUUpdater, willInstallUpdate item: SUAppcastItem) {
        reminder.record(.install)
    }

    func updaterDidNotFindUpdate(_ updater: SPUUpdater, error: any Error) {
        reminder.foundNothing()
    }

    func updater(_ updater: SPUUpdater, didFinishUpdateCycleFor updateCheck: SPUUpdateCheck, error: Error?) {
        reminder.finish(successfully: error == nil)
        if ready != reminder.ready { ready = reminder.ready }
    }
}

/// The app menu's "Check for Updates…", after About. Off while a check runs, and in a build that does not update
/// itself (the item then says why it is off).
struct CheckForUpdatesCommand: View {
    @ObservedObject var updates: AppUpdates

    var body: some View {
        if updates.available {
            Button("Check for Updates…") { updates.checkNow() }
                .disabled(!updates.canCheck)
        } else {
            Button("Updates: Not in This Build") {}
                .disabled(true)
                .help(updates.feed.unavailableNote ?? "")
        }
    }
}

/// Settings' updates rows: the automatic check and Check Now, or why this build has neither.
struct AppUpdatesRows: View {
    @ObservedObject var updates: AppUpdates

    var body: some View {
        if updates.available {
            Toggle("Check for updates automatically",
                   isOn: Binding(get: { updates.automaticallyChecks }, set: { updates.setAutomaticallyChecks($0) }))
            Button("Check Now") { updates.checkNow() }
                .disabled(!updates.canCheck)
        } else if let note = updates.feed.unavailableNote {
            Text(note).font(.footnote).foregroundStyle(Color.textSecondary)
        }
    }
}

struct AppUpdateFooter: View {
    @ObservedObject var updates: AppUpdates

    var body: some View {
        if let version = updates.ready {
            VStack(spacing: 0) {
                Divider().overlay(Color.hairline)
                Button(action: updates.checkNow) {
                    Label("Update to \(version)", systemImage: "arrow.down.circle")
                        .font(.callout)
                        .foregroundStyle(Color.textSecondary)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.horizontal, Design.Space.s16)
                        .padding(.vertical, Design.Space.s12)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .disabled(!updates.canCheck)
                .accessibilityHint("Opens the app update dialog")
            }
            .background(Color.elevated)
        }
    }
}

extension EnvironmentValues {
    /// The app's updater for the sidebar and Settings.
    @Entry var appUpdates: AppUpdates? = nil
}
