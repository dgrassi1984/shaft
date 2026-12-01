import CarPlay
import SHAFTKit
import UIKit

/// SHAFT in CarPlay: voice mode, and nothing else (a voice-based conversational app). The root is the list of the
/// instances whose voice mode is on; choosing one opens its voice conversation over it (`CarVoiceController`), in the
/// instance's current chat. Pairing, settings, the voice choice and the permissions stay on the iPhone: the car says
/// what is missing and never asks to type.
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
        interfaceController.setRootTemplate(list, animated: false) { _, _ in }
        reload()
        if let open = VoiceScreenModel.openModel { show(open) }
    }

    func templateApplicationScene(_ templateApplicationScene: CPTemplateApplicationScene,
                                  didDisconnectInterfaceController interfaceController: CPInterfaceController) {
        NSLog("SHAFT CarPlay: disconnected")
        loading?.cancel()
        let shown = voice
        voice = nil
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
                item.handler = { [weak self] _, done in
                    self?.talk(to: name)
                    done()
                }
                return item
            }
            list.emptyViewTitleVariants = ["No instance has voice mode on", "No voice instances"]
            list.emptyViewSubtitleVariants = ["Turn it on in SHAFT on iPhone: an instance's Settings → Voice."]
            list.updateSections(items.isEmpty ? [] : [CPListSection(items: items)])
        case .problem(let title, let subtitle):
            NSLog("SHAFT CarPlay: list empty: %@ (%@)", title, subtitle)
            list.emptyViewTitleVariants = [title]
            list.emptyViewSubtitleVariants = [subtitle]
            list.updateSections([])
        }
    }

    // MARK: Voice

    /// Talk to `instance` in its current chat: the conversation already open for it, else a new one (ending one open
    /// for another instance first: one conversation holds the audio).
    private func talk(to instance: String) {
        if let open = VoiceScreenModel.open(instance: instance, cid: nil) {
            show(open)
            return
        }
        guard let client = AppDelegate.shared?.model.session?.store?.client else {
            showList(.problem("Pair SHAFT on iPhone first", "Open SHAFT on iPhone when parked and pair it."))
            return
        }
        let other = VoiceScreenModel.openModel
        Task { [weak self] in
            await other?.close()
            guard let self, self.interface != nil else { return }
            self.show(VoiceScreenModel(client: client, instance: instance, cid: nil, inCar: true))
        }
    }

    private func show(_ model: VoiceScreenModel) {
        guard let interface, voice?.model !== model else { return }
        voice?.stop()
        let controller = CarVoiceController(model: model, interface: interface) { [weak self] in
            self?.voice = nil
            self?.reload()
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
            return .problem("SHAFT could not start", "Open SHAFT on iPhone when parked.")
        }
        guard let client = session.store?.client else {
            return .problem("Pair SHAFT on iPhone first", "Open SHAFT on iPhone when parked and pair it.")
        }
        do {
            guard case .value(let list, _) = try await client.instances() else {
                return .problem("The server sent no instance list", "Try again in a moment.")
            }
            return .instances(CarVoiceState.voiceInstances(list.instances))
        } catch {
            return .problem("SHAFT could not reach the server", WatchTurn.describe(error))
        }
    }

}
