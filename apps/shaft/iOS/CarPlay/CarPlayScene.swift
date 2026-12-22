import CarPlay
import SHAFTKit
import UIKit

/// SHAFT in CarPlay: voice mode, and nothing else (a voice-based conversational app). The root is the list of the
/// instances whose voice mode is on; choosing one opens its voice conversation over it (`CarVoiceController`), in the
/// instance's Main conversation. Pairing, settings, the voice choice and the permissions stay on the iPhone: the car
/// says what is missing, never asks to type, and never asks the driver to pick up the iPhone.
///
/// Voice mode already open on the iPhone shows in the car as it connects, and the car's carries on on the iPhone's voice
/// screen (`VoiceScreenModel.open`). The car disconnecting ends the conversation it shows: the microphone never keeps
/// listening in a pocket after the drive.
@MainActor
final class CarPlaySceneDelegate: UIResponder, CPTemplateApplicationSceneDelegate, CPInterfaceControllerDelegate {
    private var interface: CPInterfaceController?
    private var list: CPListTemplate?
    private var voice: CarVoiceController?
    private var loading: Task<Void, Never>?
    /// A row was chosen and its conversation is not on screen yet: further choices wait (one modal at a time).
    private var opening = false
    #if DEBUG
    private var devTalked = false
    #endif

    func templateApplicationScene(_ templateApplicationScene: CPTemplateApplicationScene,
                                  didConnect interfaceController: CPInterfaceController) {
        NSLog("SHAFT CarPlay: connected")
        interface = interfaceController
        interfaceController.delegate = self
        let list = CPListTemplate(title: "SHAFT", sections: [])
        list.emptyViewTitleVariants = ["Loading…"]
        self.list = list
        interfaceController.setRootTemplate(list, animated: false) { @Sendable _, _ in }
        reload()
        if let open = VoiceScreenModel.openModel { show(open) }
    }

    func templateApplicationScene(_ templateApplicationScene: CPTemplateApplicationScene,
                                  didDisconnectInterfaceController interfaceController: CPInterfaceController) {
        NSLog("SHAFT CarPlay: disconnected")
        loading?.cancel()
        let shown = voice
        voice = nil
        opening = false
        shown?.stop()
        if let model = shown?.model { Task { await model.close() } }
        interface = nil
        list = nil
    }

    // The list again whenever it comes back into view (a voice conversation ended): voice mode may have been turned on
    // or off meanwhile.
    func templateWillAppear(_ aTemplate: CPTemplate, animated: Bool) {
        if aTemplate === list, voice == nil { reload() }
    }

    // MARK: The instances

    private func reload() {
        loading?.cancel()
        loading = Task { [weak self] in
            let content = await CarInstances.load(AppDelegate.shared?.model)
            guard !Task.isCancelled else { return }
            self?.showList(content)
            #if DEBUG
            // SHAFT_DEV_CARPLAY_TALK=<instance>: choose it as a tap on its row would (a car screen no test can tap).
            if case .instances(let names) = content,
               let wanted = ProcessInfo.processInfo.environment["SHAFT_DEV_CARPLAY_TALK"], names.contains(wanted),
               self?.voice == nil, self?.devTalked == false {
                self?.devTalked = true
                self?.talk(to: wanted)
            }
            #endif
        }
    }

    private func showList(_ content: CarInstances) {
        guard let list else { return }
        switch content {
        case .instances(let names):
            NSLog("SHAFT CarPlay: list %@", names.joined(separator: ", "))
            let items = names.map { name in
                let item = CPListItem(text: name, detailText: "Talk", image: UIImage(systemName: "waveform"))
                item.accessoryType = .none
                item.handler = { @Sendable [weak self] _, done in
                    CarMain.run { self?.talk(to: name) }
                    done()
                }
                return item
            }
            list.emptyViewTitleVariants = ["No instance has voice mode on", "No voice instances"]
            list.emptyViewSubtitleVariants = ["Voice mode is an instance's setting."]
            list.updateSections(items.isEmpty ? [] : [CPListSection(items: items)])
        case .problem(let title, let subtitle):
            NSLog("SHAFT CarPlay: list empty: %@ (%@)", title, subtitle)
            list.emptyViewTitleVariants = [title]
            list.emptyViewSubtitleVariants = [subtitle]
            list.updateSections([])
        }
    }

    // MARK: Voice

    /// Talk to `instance` in Main (the `cid` the iPhone's Main chat uses, so the two find the same conversation): the
    /// conversation already open for it, else a new one (ending one open for another instance first: one conversation
    /// holds the audio).
    private func talk(to instance: String) {
        guard voice == nil, !opening else { return }
        if let open = VoiceScreenModel.open(instance: instance, cid: ChatRef.fromID) {
            show(open)
            return
        }
        guard let store = AppDelegate.shared?.model.session?.store else {
            showList(CarInstances.notPaired)
            return
        }
        opening = true
        let other = VoiceScreenModel.openModel
        Task { [weak self] in
            await other?.close()
            guard let self, self.opening, self.interface != nil else { return }
            self.opening = false
            let model = VoiceScreenModel(client: store.client, instance: instance, cid: ChatRef.fromID, inCar: true)
            model.draftOwner = store
            self.show(model)
        }
    }

    private func show(_ model: VoiceScreenModel) {
        guard let interface, voice == nil else { return }
        let controller = CarVoiceController(model: model, interface: interface) { [weak self] done in
            guard let self, self.voice === done else { return }
            self.voice = nil
            self.reload()
        }
        voice = controller
        controller.present()
    }
}

/// What the car's list shows: the instances with voice mode on, or why there are none to show.
enum CarInstances: Equatable {
    case instances([String])
    case problem(String, String)

    @MainActor
    static func load(_ model: AppModel?) async -> CarInstances {
        guard let session = model?.session else {
            return .problem("SHAFT could not start", "Its pairing could not be read.")
        }
        guard let client = session.store?.client else { return notPaired }
        do {
            guard case .value(let list, _) = try await client.instances() else {
                return .problem("The server sent no instance list", "Try again in a moment.")
            }
            return .instances(CarVoiceState.voiceInstances(list.instances))
        } catch {
            return .problem("SHAFT could not reach the server", WatchTurn.describe(error))
        }
    }

    static let notPaired = CarInstances.problem("SHAFT is not paired", "It has no server to talk to yet.")

}
