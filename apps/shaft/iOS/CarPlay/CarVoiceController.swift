import CarPlay
import SHAFTKit
import UIKit

/// One voice conversation on the car's screen: a voice control template over the list, driven by a
/// `VoiceScreenModel` (the one the iPhone's voice screen uses). Mute shares the action row with Send or Add when
/// both fit. The bar holds End, EN/IT, and Auto/Manual, with room for a map when one is available.
///
/// The screen says only the state, in a few words: nothing to read while driving. A start that fails becomes an alert
/// with what is missing; Download fetches a missing speech model, OK ends.
///
/// What is presented follows the model, one step at a time (`reconcile`): the voice template while it starts or runs,
/// the alert while it has a problem, nothing once it closed. Each dismissal or presentation waits for the previous one
/// to finish (CarPlay presents one modal at a time), and the model's phase, not the alert's buttons, decides what
/// comes next: a problem fixed on the iPhone (Try again there) brings the voice template back by itself.
@MainActor
final class CarVoiceController {
    private enum Modal: Equatable {
        case none
        case voice
        case alert(VoiceStartProblem)
    }

    let model: VoiceScreenModel
    private weak var interface: CPInterfaceController?
    private let finished: (CarVoiceController) -> Void
    private let openInMaps: @MainActor (ChatMap) async -> Bool?
    private var route: ChatMap?
    private var routeFetch: Task<Void, Never>?
    private var routeRequest = 0
    private var barLayout: (leading: [CarVoiceBarItem], trailing: [CarVoiceBarItem])?
    private lazy var template = CPVoiceControlTemplate(voiceControlStates: CarVoiceState.allCases.map { state($0) })

    private lazy var endButton = CPBarButton(title: "End") { @Sendable [weak self] _ in
        UXLog.shared.record(.control, "end", surface: .carplay)
        CarMain.run { self?.end() }
    }

    private lazy var muteButton = CPBarButton(title: "Mute") { @Sendable [weak self] _ in
        UXLog.shared.record(.control, "mute", surface: .carplay)
        CarMain.run {
            guard let self, let muted = self.model.session?.muted else { return }
            Task { await self.model.setMuted(!muted) }
        }
    }

    private lazy var routeButton = CPBarButton(title: "Route") { @Sendable [weak self] _ in
        UXLog.shared.record(.control, "route", surface: .carplay)
        CarMain.run { self?.openRoute() }
    }

    /// What CarPlay shows now, and whether a dismissal or presentation is under way.
    private var shown = Modal.none
    /// The template this controller presented and believes is up: what CarPlay presents is checked against it, since
    /// an alert's button may dismiss the alert by itself, and a dismissal may fail.
    private var presented: CPTemplate?
    private var failedDismissals = 0
    private var moving = false
    private var stopped = false
    private var didFinish = false
    /// The state the template should show. It drops changes that come too fast, so `settle` keeps asking until the
    /// template shows it.
    private var wanted: CarVoiceState = .starting
    private var stateAt: TimeInterval?
    private var settle: Task<Void, Never>?
    private var choseSystemVoice = false

    init(model: VoiceScreenModel, interface: CPInterfaceController, openInMaps: @escaping @MainActor (ChatMap) async -> Bool?,
         finished: @escaping (CarVoiceController) -> Void) {
        self.model = model
        self.interface = interface
        self.openInMaps = openInMaps
        self.finished = finished
    }

    /// Show the conversation and start it (a model the iPhone already runs carries on).
    func present() {
        model.shownInCar = true
        model.onReplyEnd = { [weak self] in self?.refreshRoute() }
        model.begin()
        refreshRoute()
        watch()
    }

    /// The car let go (disconnected): no more drawing. The model's owner decides whether it ends.
    func stop() {
        stopped = true
        settle?.cancel()
        routeFetch?.cancel()
        model.onReplyEnd = nil
        model.shownInCar = false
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
        let phase = model.phase
        let closed = model.closed
        if case .choosingVoice = phase {
            // Never asked in the car: voice mode opened on the iPhone may be waiting on its voice picker. The system
            // voice speaks this time, and says so; the choice stays open on the iPhone. Once per visit to the picker
            // (a language switch may bring it back).
            if !choseSystemVoice {
                choseSystemVoice = true
                Task { await model.startWithSystemVoice() }
            }
        } else {
            choseSystemVoice = false
        }
        let state = CarVoiceState(phase: phase, session: model.session?.state, muted: model.session?.muted)
        if #available(iOS 26.4, *) { renderBar(state) }
        if closed { routeFetch?.cancel() }
        if wanted != state { NSLog("SHAFT CarPlay: voice %@ (%@)", state.rawValue, model.instance) }
        if stateAt == nil || state != wanted {
            let at = ProcessInfo.processInfo.systemUptime
            let ms = stateAt.map { Int((at - $0) * 1000) }
            let word: UXWord = switch state {
            case .starting: "starting"
            case .listening: "listening"
            case .thinking: "thinking"
            case .speaking: "speaking"
            case .muted: "muted"
            }
            UXLog.shared.record(.voice, "state", ms: ms, surface: .carplay, ["state": .word(word)])
            stateAt = at
        }
        wanted = state
        reconcile(closed: closed, phase: phase)
        if shown == .voice { activate() }
    }

    /// The modal the model asks for.
    private static func desired(closed: Bool, phase: VoiceScreenModel.Phase) -> Modal {
        if closed { return .none }
        if case .problem(let problem) = phase { return .alert(problem) }
        return .voice
    }

    /// One step towards what the model asks for; the step's completion takes the next.
    private func reconcile() {
        reconcile(closed: model.closed, phase: model.phase)
    }

    private func reconcile(closed: Bool, phase: VoiceScreenModel.Phase) {
        guard !stopped, !moving, let interface else { return }
        if shown != .none, let presented, interface.presentedTemplate !== presented {
            shown = .none                            // gone without us (an alert's own button)
            self.presented = nil
        }
        let goal = Self.desired(closed: closed, phase: phase)
        guard goal != shown else {
            if goal == .none { finish() }
            return
        }
        moving = true
        if shown != .none {
            interface.dismissTemplate(animated: true) { @Sendable [weak self] _, error in CarMain.run {
                guard let self else { return }
                self.moving = false
                if let presented = self.presented, self.interface?.presentedTemplate === presented {
                    // Still up: try again a few times, then let go rather than loop.
                    self.failedDismissals += 1
                    NSLog("SHAFT CarPlay: dismissing did not work (%d): %@", self.failedDismissals,
                          String(describing: error))
                    guard self.failedDismissals < 3 else {
                        self.shown = .none
                        self.presented = nil
                        self.finish()
                        return
                    }
                } else {
                    self.shown = .none
                    self.presented = nil
                    self.failedDismissals = 0
                }
                self.reconcile()
            } }
            return
        }
        switch goal {
        case .none:
            moving = false
            finish()
        case .voice:
            let template = template
            interface.presentTemplate(template, animated: true) { @Sendable [weak self] presented, error in CarMain.run {
                guard let self else { return }
                self.moving = false
                guard presented else {
                    NSLog("SHAFT CarPlay: the voice template did not show: %@", String(describing: error))
                    self.end()
                    return
                }
                self.presented = template
                self.shown = .voice
                guard !self.stopped else { return }
                self.activate()
                self.reconcile()
            } }
        case .alert(let problem):
            NSLog("SHAFT CarPlay: voice did not start: %@", problem.message)
            let alert = alert(problem)
            interface.presentTemplate(alert, animated: true) { @Sendable [weak self] presented, error in CarMain.run {
                guard let self else { return }
                self.moving = false
                guard presented else {
                    NSLog("SHAFT CarPlay: the alert did not show: %@", String(describing: error))
                    self.end()
                    return
                }
                self.presented = alert
                self.shown = .alert(problem)
                self.reconcile()
            } }
        }
    }

    /// Show `wanted`, asking again (every half second, for up to ten seconds) while the template's rate limit drops it.
    private func activate() {
        guard template.activeStateIdentifier != wanted.rawValue else { return }
        template.activateVoiceControlState(withIdentifier: wanted.rawValue)
        guard settle == nil else { return }
        settle = Task { [weak self] in
            for _ in 0..<20 {
                try? await Task.sleep(for: .milliseconds(500))
                guard let self, !Task.isCancelled, !self.stopped, self.shown == .voice else { break }
                if self.template.activeStateIdentifier == self.wanted.rawValue { break }
                self.template.activateVoiceControlState(withIdentifier: self.wanted.rawValue)
            }
            self?.settle = nil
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

    /// Mute or Unmute first, then Send while listening or Add while thinking or speaking.
    /// Send or Add takes priority when the car has one action slot.
    @available(iOS 26.4, *)
    private func buttons(_ state: CarVoiceState) -> [CPButton] {
        state.actions(room: CPVoiceControlState.maximumActionButtonCount).map { action in
            switch action {
            case .mute:
                let muted = state == .muted
                let mute = CPButton(image: CarVoiceImages.button(muted ? "mic.fill" : "mic.slash.fill")) { @Sendable [weak self] _ in
                    UXLog.shared.record(.control, "mute", surface: .carplay)
                    CarMain.run {
                        guard let self else { return }
                        Task { await self.model.setMuted(!muted) }
                    }
                }
                mute.title = muted ? "Unmute" : "Mute"
                return mute
            case .send:
                let send = CPButton(image: CarVoiceImages.button("arrow.up.circle.fill")) { @Sendable [weak self] _ in
                    UXLog.shared.record(.control, "send", surface: .carplay)
                    CarMain.run { self?.model.submit() }
                }
                send.title = "Send"
                return send
            case .add:
                let add = CPButton(image: CarVoiceImages.button("plus.bubble.fill")) { @Sendable [weak self] _ in
                    UXLog.shared.record(.control, "add", surface: .carplay)
                    CarMain.run { self?.model.add() }
                }
                add.title = "Add"
                return add
            }
        }
    }

    /// Auto: a pause sends your turn. Manual: only Send does. Tapping switches, and the iPhone keeps the choice.
    private lazy var sendModeButton = CPBarButton(title: "Auto") { @Sendable [weak self] _ in
        UXLog.shared.record(.control, "send_mode", surface: .carplay)
        CarMain.run {
            guard let self else { return }
            self.model.setAutoSend(!self.model.autoSend)
        }
    }

    static func sendModeTitle(_ autoSend: Bool) -> String { autoSend ? "Auto" : "Manual" }

    private lazy var languageButton = CPBarButton(title: "EN") { @Sendable [weak self] _ in
        UXLog.shared.record(.control, "language", surface: .carplay)
        CarMain.run {
            guard let self else { return }
            Task { await self.model.switchLanguage(to: self.model.language == .en ? .it : .en) }
        }
    }

    @available(iOS 26.4, *)
    private func renderBar(_ state: CarVoiceState) {
        let map = route.flatMap { $0.isExpired ? nil : $0 }
        let layout = CarVoiceState.barItems(room: CPVoiceControlState.maximumActionButtonCount, hasRoute: map != nil)
        if layout.leading.contains(.mute) {
            muteButton.title = state == .muted ? "Unmute" : "Mute"
            muteButton.isEnabled = state.canMute
        }
        languageButton.title = model.language == .en ? "EN" : "IT"
        languageButton.isEnabled = model.canSwitchLanguage
        sendModeButton.title = Self.sendModeTitle(model.autoSend)
        if let map { routeButton.title = map.placesOnly ? "Map" : "Route" }

        guard barLayout?.leading != layout.leading || barLayout?.trailing != layout.trailing else { return }
        barLayout = layout
        template.leadingNavigationBarButtons = layout.leading.map(barButton)
        template.trailingNavigationBarButtons = layout.trailing.map(barButton)
    }

    @available(iOS 26.4, *)
    private func barButton(_ item: CarVoiceBarItem) -> CPBarButton {
        switch item {
        case .end: endButton
        case .mute: muteButton
        case .route: routeButton
        case .language: languageButton
        case .sendMode: sendModeButton
        }
    }

    // MARK: Maps

    private func refreshRoute() {
        guard #available(iOS 26.4, *), !stopped, !model.closed else { return }
        routeRequest += 1
        guard routeFetch == nil else { return }
        routeFetch = Task { [weak self] in
            defer { self?.routeFetch = nil }
            while let self, !Task.isCancelled, !self.model.closed {
                let request = self.routeRequest
                let ref = ChatRef(cid: self.model.cid) ?? .current
                let replies = try? await CarPlaySceneDelegate.routeReplies(self.model.client, instance: self.model.instance, ref: ref)
                guard !Task.isCancelled, !self.model.closed else { return }
                if request != self.routeRequest { continue }
                if let replies {
                    self.route = CarVoiceState.latestRoute(in: replies, since: self.model.startedAt)
                    self.renderBar(self.wanted)
                }
                return
            }
        }
    }

    private func openRoute() {
        guard let route, !route.isExpired, !stopped, !model.closed else { return }
        Task {
            guard !stopped, !model.closed, await openInMaps(route) == false,
                  !stopped, !model.closed, let session = model.session else { return }
            session.announce(session.language == .en ? "I couldn't open Maps." : "Non sono riuscito ad aprire Mappe.")
        }
    }

    // MARK: Ending

    /// End (the button, OK, a presentation that failed): the model closes, and what shows follows it away.
    private func end() {
        Task { await model.close() }
    }

    private func finish() {
        guard !didFinish else { return }
        didFinish = true
        stop()
        finished(self)
    }

    /// A start problem, its words longest first. Download fetches a missing speech model (the model's phase then
    /// brings the voice template back); OK ends.
    private func alert(_ problem: VoiceStartProblem) -> CPAlertTemplate {
        var actions = [CPAlertAction(title: "OK", style: .cancel) { @Sendable [weak self] _ in
            UXLog.shared.record(.control, "alert_ok", surface: .carplay)
            CarMain.run { self?.end() }
        }]
        if case .downloadModel(let language) = problem.fix {
            actions.insert(CPAlertAction(title: "Download", style: .default) { @Sendable [weak self] _ in
                UXLog.shared.record(.control, "alert_download", surface: .carplay)
                CarMain.run {
                    guard let self else { return }
                    Task { await self.model.download(language) }
                }
            }, at: 0)
        }
        return CPAlertTemplate(titleVariants: CarVoiceState.problemTitles(problem), actions: actions)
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
        case .openSettings(.microphone): "Microphone not allowed"
        case .openSettings(.speechRecognition): "Speech recognition not allowed"
        case nil: "Voice mode did not start"
        }
        return [problem.message, short]
    }
}

/// CarPlay calls some handlers off the main queue: a voice control template's buttons arrive on an XPC queue. A closure
/// written inside a `@MainActor` type is isolated to it, and Swift traps when it runs elsewhere (End crashed the app in
/// the car, 0.103.0). So every CarPlay handler and completion is `@Sendable` (not isolated) and comes here.
enum CarMain {
    nonisolated static func run(_ body: @escaping @MainActor @Sendable () -> Void) {
        if Thread.isMainThread {
            MainActor.assumeIsolated { body() }
        } else {
            DispatchQueue.main.async { body() }
        }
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
