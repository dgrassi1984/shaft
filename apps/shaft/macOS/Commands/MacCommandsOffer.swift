import Foundation
import Observation
import SHAFTKit
import SwiftUI

/// Tracks whether this run of the app paired via a pasted link so the one-time offer appears only to newly paired
/// remote Macs once the server confirms commands are available.
@MainActor
@Observable
final class MacCommandsOfferState {
    static let shared = MacCommandsOfferState()
    static let offeredKey = "macCommands.offered"

    /// Never persisted: existing pairings at launch stay false and never see the offer.
    private(set) var pairedThisRun = false

    static func notePastedPairing() {
        shared.pairedThisRun = true
    }

    func consumeIfReady(availability: MacCommandHost.Availability,
                        isOn: Bool,
                        defaults: UserDefaults = .standard) -> Bool {
        guard pairedThisRun else { return false }
        switch availability {
        case .available:
            pairedThisRun = false
            guard !isOn, !defaults.bool(forKey: Self.offeredKey) else { return false }
            defaults.set(true, forKey: Self.offeredKey)
            return true
        case .serverIsHere, .oldServer:
            pairedThisRun = false
            return false
        case .unpaired, .checking:
            return false
        }
    }
}

/// Presents `MacCommandsOffer` once after a pasted-link pairing in this run, when the server supports commands.
struct MacCommandsOfferPresenter: ViewModifier {
    let store: InstancesStore
    let isDemo: Bool
    @Environment(MacCommandHost.self) private var host: MacCommandHost?
    @State private var presented = false

    func body(content: Content) -> some View {
        let offerState = MacCommandsOfferState.shared
        content
            .onChange(of: host?.availability, initial: true) { checkOffer() }
            .onChange(of: offerState.pairedThisRun) { checkOffer() }
            .sheet(isPresented: $presented) {
                if let host {
                    MacCommandsOffer(host: host, store: store)
                }
            }
    }

    private func checkOffer() {
        guard !isDemo, !presented, let host else { return }
        if MacCommandsOfferState.shared.consumeIfReady(availability: host.availability, isOn: host.isOn) {
            presented = true
        }
    }
}

/// One-time onboarding sheet shown after pairing this Mac with a remote SHAFT server via a pasted link.
struct MacCommandsOffer: View {
    let host: MacCommandHost
    let store: InstancesStore
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            VStack(alignment: .leading, spacing: Design.Space.s8) {
                Text("Let instances run commands on this Mac?")
                    .font(.title2.bold())
                    .foregroundStyle(Color.textPrimary)
                Text("""
                    Instances you choose can run terminal commands here with your user's permissions. You decide for \
                    each instance whether it asks first or runs freely.
                    """)
                    .foregroundStyle(Color.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .padding([.horizontal, .top], Design.Space.s24)
            .padding(.bottom, Design.Space.s12)

            Form {
                MacCommandsForm(host: host, store: store)
            }
            .formStyle(.grouped)
            .scrollContentBackground(.hidden)

            HStack {
                Text("You can change this later in Settings → Commands.")
                    .font(.footnote)
                    .foregroundStyle(Color.textSecondary)
                Spacer(minLength: Design.Space.s12)
                Button(host.isOn ? "Done" : "Not now") { dismiss() }
                    .keyboardShortcut(host.isOn ? .defaultAction : .cancelAction)
                    .disabled(host.isChanging)
            }
            .padding(.horizontal, Design.Space.s24)
            .padding(.vertical, Design.Space.s16)
            .overlay(alignment: .top) { Rectangle().fill(Color.hairline).frame(height: 1) }
        }
        .background(Color.canvas)
        .frame(minWidth: 480, idealWidth: 520, minHeight: 380, idealHeight: 440)
        // Closed as "Not now" while a choice goes through, commands would be on all the same.
        .interactiveDismissDisabled(host.isChanging)
        .uxScreen("mac_commands.offer")
        // No text fields to lose: let the app quit cleanly while this sheet is open.
        .presentationPreventsAppTermination(false)
    }
}
