import Foundation
import Observation
import SHAFTKit
import SwiftUI

@MainActor
@Observable
final class MacMailbox {
    private(set) var available = false
    private(set) var enabled = false
    private(set) var changing = false
    private(set) var state: MailboxCourier.State = .off

    private let cloud = CloudMailbox()
    var canEnable: Bool { cloud != nil && !changing }
    private var client: APIClient?
    private var polling: Task<Void, Never>?
    private var courier: MailboxCourier?
    private var activity: (any NSObjectProtocol)?

    /// Observe pairing at the app level, including while its main window is closed.
    func observe(_ model: AppModel) {
        let client = withObservationTracking {
            guard let session = model.session, session.isPaired, !session.isDemo else { return nil as APIClient? }
            return session.store?.client
        } onChange: { [weak self, weak model] in
            Task { @MainActor in
                if let model { self?.observe(model) }
            }
        }
        guard self.client !== client else { return }
        stopPolling()
        self.client = client
        available = client != nil
        changing = false
        updateEnabled(false)
        state = .off
        if let client { startPolling(client) }
    }

    func setEnabled(_ on: Bool) async {
        guard let client, canEnable else { return }
        changing = true
        stopPolling()
        let problem: String?
        do {
            let enabled = try await client.setMailboxEnabled(on)
            guard self.client === client else { return }
            updateEnabled(enabled)
            state = enabled ? .waiting : .off
            problem = nil
        } catch {
            guard self.client === client else { return }
            problem = error.localizedDescription
        }
        changing = false
        startPolling(client)
        if let problem { state = .problem(problem) }
    }

    func refreshIfOff() {
        guard let client, !enabled, canEnable else { return }
        stopPolling()
        startPolling(client)
    }

    private func startPolling(_ client: APIClient) {
        guard let cloud else {
            state = .problem(CloudMailbox.hasCloudKitEntitlement
                             ? "This Mac app is missing its iCloud configuration."
                             : "This Mac app was built without iCloud.")
            return
        }
        let courier = MailboxCourier(transport: cloud, client: client, language: { VoicePreferences.language(for: $0) })
        self.courier = courier
        polling = Task { [weak self] in
            while !Task.isCancelled {
                let delay = await courier.poll(onEnabled: { [weak self] enabled in self?.updateEnabled(enabled) })
                guard !Task.isCancelled else { return }
                self?.state = courier.state
                do { try await Task.sleep(for: .seconds(delay)) } catch { return }
            }
        }
    }

    private func stopPolling() {
        polling?.cancel()
        polling = nil
        courier?.stop()
        courier = nil
    }

    private func updateEnabled(_ on: Bool) {
        enabled = on
        if on {
            if state == .off { state = .waiting }
            if activity == nil {
                activity = ProcessInfo.processInfo.beginActivity(options: .userInitiatedAllowingIdleSystemSleep,
                                                                 reason: "Pick up SHAFT Watch mailbox requests")
            }
        } else if let activity {
            ProcessInfo.processInfo.endActivity(activity)
            self.activity = nil
        }
    }
}

extension EnvironmentValues {
    @Entry var macMailbox: MacMailbox?
}

struct WatchMailboxRow: View {
    let mailbox: MacMailbox

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            Toggle("Apple Watch without iPhone", isOn: Binding(
                get: { mailbox.enabled },
                set: { on in Task { await mailbox.setEnabled(on) } }))
                .disabled(!mailbox.canEnable)
            Text("Keep SHAFT open on this Mac and use the same iCloud account on both devices. SHAFT encrypts messages before sending them to iCloud.")
                .font(.footnote)
                .foregroundStyle(Color.textSecondary)
            Group {
                switch mailbox.state {
                case .off:
                    Text("Off")
                case .waiting:
                    Text("Waiting for Watch requests")
                case .pickedUp(let date):
                    Text("Last picked up at \(date.formatted(date: .abbreviated, time: .shortened))")
                case .problem(let message):
                    Text(message).foregroundStyle(Color.warning)
                }
            }
            .font(.footnote)
            .foregroundStyle(Color.textSecondary)
        }
        .onAppear { mailbox.refreshIfOff() }
    }
}
