import CarPlay
import SHAFTKit
import UIKit

/// One voice conversation on the car's screen: a voice control template over the list, driven by a
/// `VoiceScreenModel` (the one the iPhone's voice screen uses), with Mute and End as its buttons and EN/IT in the bar.
///
/// The screen says only the state, in a few words: nothing to read while driving. A start that fails becomes an alert
/// with what is missing (the fix is on the iPhone, except a speech model, which Download fetches).
@MainActor
final class CarVoiceController {
    let model: VoiceScreenModel
    private weak var interface: CPInterfaceController?
    private let finished: () -> Void
    private var template: CPVoiceControlTemplate?
    private var alertShown = false
    private var stopped = false
    /// The state the template should show; the template drops changes that come too fast, so it is checked again
    /// shortly after each one (`settle`).
    private var wanted: CarVoiceState = .starting
    private var settle: Task<Void, Never>?

    init(model: VoiceScreenModel, interface: CPInterfaceController, finished: @escaping () -> Void) {
        self.model = model
        self.interface = interface
        self.finished = finished
    }

    func present() {
        guard let interface else { return }
        let template = CPVoiceControlTemplate(voiceControlStates: CarVoiceState.allCases.map { state($0) })
        if #available(iOS 26.4, *) {
            template.trailingNavigationBarButtons = [languageButton()]
        }
        self.template = template
        interface.presentTemplate(template, animated: true) { [weak self] presented, error in
            guard let self else { return }
            guard presented else {
                NSLog("SHAFT CarPlay: the voice template did not show: %@", String(describing: error))
                self.end()
                return
            }
            NSLog("SHAFT CarPlay: voice shown (%@)", self.model.instance)
            self.model.begin()
            self.watch()
        }
    }

    /// The car let go (disconnected, or another conversation took its place): no more drawing. The model's owner
    /// decides whether it ends.
    func stop() {
        stopped = true
        settle?.cancel()
    }

    // MARK: Following the model

    private func watch() {
        guard !stopped else { return }
        withObservationTracking {
            render()
        } onChange: { [weak self] in
            Task { @MainActor in self?.watch() }
        }
    }

    private func render() {
        if model.closed {
            dismiss()
            return
        }
        switch model.phase {
        case .problem(let problem):
            showProblem(problem)
        case .choosingVoice:
            // Never asked in the car (inCar), but voice mode opened on the iPhone may be waiting on its
            // voice picker: that choice is made on the iPhone.
            showProblem(VoiceStartProblem(message: "Choose a voice for \(model.instance) on iPhone first.", fix: nil))
        default:
            let state = CarVoiceState(phase: model.phase, session: model.session?.state, muted: model.session?.muted)
            if #available(iOS 26.4, *), let language = template?.trailingNavigationBarButtons.first {
                language.title = model.language == .en ? "EN" : "IT"
                language.isEnabled = model.canSwitchLanguage
            }
            activate(state)
        }
    }

    private func activate(_ state: CarVoiceState) {
        if wanted != state || template?.activeStateIdentifier == nil {
            NSLog("SHAFT CarPlay: voice %@ (%@)", state.rawValue, model.instance)
        }
        wanted = state
        guard let template, template.activeStateIdentifier != state.rawValue else { return }
        template.activateVoiceControlState(withIdentifier: state.rawValue)
        settle?.cancel()
        settle = Task { [weak self] in
            try? await Task.sleep(for: .milliseconds(700))
            guard let self, !Task.isCancelled, !self.stopped, let template = self.template else { return }
            if template.activeStateIdentifier != self.wanted.rawValue {
                template.activateVoiceControlState(withIdentifier: self.wanted.rawValue)
            }
        }
    }

    // MARK: The template

    private func state(_ state: CarVoiceState) -> CPVoiceControlState {
        let made = CPVoiceControlState(identifier: state.rawValue, titleVariants: state.titles(model.instance),
                                       image: CarVoiceImages.image(state), repeats: false)
        if #available(iOS 26.4, *) {
            made.actionButtons = buttons(state)
        }
        return made
    }

    @available(iOS 26.4, *)
    private func buttons(_ state: CarVoiceState) -> [CPButton] {
        var buttons: [CPButton] = []
        if state.canMute {
            let muted = state == .muted
            let mute = CPButton(image: CarVoiceImages.button(muted ? "mic.fill" : "mic.slash.fill")) { [weak self] _ in
                guard let self else { return }
                Task { await self.model.setMuted(!muted) }
            }
            mute.title = muted ? "Unmute" : "Mute"
            buttons.append(mute)
        }
        let end = CPButton(image: CarVoiceImages.button("xmark")) { [weak self] _ in self?.end() }
        end.title = "End"
        buttons.append(end)
        return Array(buttons.prefix(CPVoiceControlState.maximumActionButtonCount))
    }

    @available(iOS 26.4, *)
    private func languageButton() -> CPBarButton {
        CPBarButton(title: model.language == .en ? "EN" : "IT") { [weak self] _ in
            guard let self else { return }
            Task { await self.model.switchLanguage(to: self.model.language == .en ? .it : .en) }
        }
    }

    // MARK: Ending

    private func end() {
        Task { await model.close() }       // render() sees it closed and dismisses
        dismiss()
    }

    private func dismiss() {
        guard !stopped else { return }
        stopped = true
        settle?.cancel()
        let finished = finished
        guard let interface, interface.presentedTemplate != nil else {
            finished()
            return
        }
        interface.dismissTemplate(animated: true) { _, _ in finished() }
    }

    /// The start failed: an alert in place of the voice template, its words ordered longest first. Download fetches a
    /// missing speech model and starts again; OK ends.
    private func showProblem(_ problem: VoiceStartProblem) {
        guard !alertShown, let interface else { return }
        alertShown = true
        settle?.cancel()
        NSLog("SHAFT CarPlay: voice did not start: %@", problem.message)
        var actions = [CPAlertAction(title: "OK", style: .cancel) { [weak self] _ in self?.end() }]
        if case .downloadModel(let language) = problem.fix {
            actions.insert(CPAlertAction(title: "Download", style: .default) { [weak self] _ in
                guard let self else { return }
                self.alertShown = false
                interface.dismissTemplate(animated: true) { _, _ in
                    interface.presentTemplate(self.template ?? CPVoiceControlTemplate(voiceControlStates: []),
                                              animated: true) { _, _ in }
                    Task { await self.model.download(language) }
                }
            }, at: 0)
        }
        let alert = CPAlertTemplate(titleVariants: CarVoiceState.problemTitles(problem), actions: actions)
        interface.dismissTemplate(animated: false) { _, _ in
            interface.presentTemplate(alert, animated: true) { _, _ in }
        }
    }
}

extension CarVoiceState {
    init(phase: VoiceScreenModel.Phase, session: VoiceState?, muted: Bool?) {
        self.init(running: phase == .running, session: session, muted: muted ?? false)
    }

    @MainActor func titles(_ instance: String) -> [String] {
        titles(name: VoiceSetup.spokenName(instance))
    }

    static func problemTitles(_ problem: VoiceStartProblem) -> [String] {
        let short = switch problem.fix {
        case .downloadModel: "Speech model needed"
        case .openSettings: "Allow it on iPhone"
        case nil: "Voice mode did not start"
        }
        return [problem.message, short]
    }
}

/// The state pictures and the button icons, from SF Symbols in the car's palette.
enum CarVoiceImages {
    static func image(_ state: CarVoiceState) -> UIImage? {
        let name = switch state {
        case .starting: "hourglass"
        case .listening: "mic.fill"
        case .thinking: "ellipsis"
        case .speaking: "waveform"
        case .muted: "mic.slash.fill"
        }
        let config = UIImage.SymbolConfiguration(pointSize: 72, weight: .regular)
        return UIImage(systemName: name, withConfiguration: config)?.withTintColor(.label, renderingMode: .alwaysOriginal)
    }

    static func button(_ name: String) -> UIImage {
        let config = UIImage.SymbolConfiguration(pointSize: 22, weight: .semibold)
        return UIImage(systemName: name, withConfiguration: config) ?? UIImage()
    }
}
