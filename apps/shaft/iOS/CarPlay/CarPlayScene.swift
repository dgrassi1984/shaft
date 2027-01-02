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
    private weak var scene: CPTemplateApplicationScene?
    private var interface: CPInterfaceController?
    private var list: CPListTemplate?
    private var voice: CarVoiceController?
    private var loading: Task<Void, Never>?
    private var conversation: (instance: String, ref: ChatRef, since: Date?)?
    private var shownContent: CarInstances?
    private var shownMap: ChatMap?
    private var routeRow: CPListItem?
    private var shownProblem: String?
    /// A row was chosen and its conversation is not on screen yet: further choices wait (one modal at a time).
    private var opening = false
    private var connectedAt: TimeInterval?
    private var listScreen: UUID?
    private var voiceScreen: UUID?
    #if DEBUG
    private var devTalked = false
    #endif

    func templateApplicationScene(_ templateApplicationScene: CPTemplateApplicationScene,
                                  didConnect interfaceController: CPInterfaceController) {
        NSLog("SHAFT CarPlay: connected")
        UXApp.carConnected(templateApplicationScene)
        connectedAt = ProcessInfo.processInfo.systemUptime
        UXLog.shared.record(.notice, "car_connected", surface: .carplay)
        scene = templateApplicationScene
        interface = interfaceController
        interfaceController.delegate = self
        let list = CPListTemplate(title: "SHAFT", sections: [])
        list.emptyViewTitleVariants = ["Loading…"]
        self.list = list
        interfaceController.setRootTemplate(list, animated: false) { @Sendable _, _ in }
        if let open = VoiceScreenModel.openModel { show(open) }
        else { reload() }
    }

    func templateApplicationScene(_ templateApplicationScene: CPTemplateApplicationScene,
                                  didDisconnectInterfaceController interfaceController: CPInterfaceController) {
        NSLog("SHAFT CarPlay: disconnected")
        loading?.cancel()
        loading = nil
        scene = nil
        shownContent = nil
        shownMap = nil
        routeRow = nil
        shownProblem = nil
        let shown = voice
        voice = nil
        opening = false
        UXLog.shared.screenOut(listScreen)
        UXLog.shared.screenOut(voiceScreen)
        listScreen = nil
        voiceScreen = nil
        let ms = connectedAt.map { Int((ProcessInfo.processInfo.systemUptime - $0) * 1000) }
        connectedAt = nil
        UXLog.shared.record(.notice, "car_disconnected", ms: ms, surface: .carplay)
        UXApp.carDisconnected(templateApplicationScene)
        if let model = shown?.model, !model.closed, let session = model.session, let startedAt = model.startedAt {
            ReadAloudRequests.shared.carHandoff = CarHandoff(instance: model.instance, cid: session.conversationID,
                                                             time: .now, startedAt: startedAt, state: session.state)
        }
        shown?.stop()
        if let model = shown?.model { Task { await model.close(surface: .carplay) } }
        interface = nil
        list = nil
    }

    // The list again whenever it comes back into view (a voice conversation ended): voice mode may have been turned on
    // or off meanwhile.
    func templateWillAppear(_ aTemplate: CPTemplate, animated: Bool) {
        if aTemplate === list, voice == nil { reload() }
    }

    func templateDidAppear(_ aTemplate: CPTemplate, animated: Bool) {
        guard interface != nil else { return }
        if aTemplate === list {
            if listScreen == nil { listScreen = UXLog.shared.screenIn("car.list", surface: .carplay) }
        } else if aTemplate is CPVoiceControlTemplate {
            if voiceScreen == nil { voiceScreen = UXLog.shared.screenIn("car.voice", surface: .carplay) }
        } else { return }
        UXApp.screenDrawn(surface: .carplay)
    }

    func templateDidDisappear(_ aTemplate: CPTemplate, animated: Bool) {
        if aTemplate === list {
            UXLog.shared.screenOut(listScreen)
            listScreen = nil
        } else if aTemplate is CPVoiceControlTemplate {
            UXLog.shared.screenOut(voiceScreen)
            voiceScreen = nil
        }
    }

    // MARK: The instances

    private func reload() {
        guard loading == nil, voice == nil, !opening else { return }
        loading = Task { [weak self] in
            let content = await CarInstances.load(AppDelegate.shared?.model)
            guard let self, !Task.isCancelled else { return }
            defer { if !Task.isCancelled { self.loading = nil } }
            guard self.voice == nil, !self.opening else { return }
            let names: [String]
            switch content {
            case .cancelled:
                // Nothing on screen yet: a row to ask again, not "Loading…" with no read behind it.
                if self.shownContent == nil { self.showList(.failed("The request was stopped.")) }
                return
            case .failed(let problem):
                if let shown = self.shownContent, case .instances = shown {
                    self.showList(shown, map: self.shownMap, problem: problem)
                } else {
                    self.showList(content)
                }
                return
            case .problem:
                self.showList(content)
                return
            case .instances(let instances):
                names = instances
            }
            // The route may be from an instance no longer listed.
            if self.conversation == nil, self.shownContent != content { self.shownMap = nil }
            // The instances at once; the route's row when their newest answers have been read.
            self.showList(content, map: self.shownMap, problem: self.shownProblem)
            guard let route = await self.latestMap(names),
                  !Task.isCancelled, self.voice == nil, !self.opening else { return }
            self.showList(content, map: route.map, problem: route.problem)
            #if DEBUG
            // SHAFT_DEV_CARPLAY_TALK=<instance>: choose it as a tap on its row would (a car screen no test can tap).
            if let wanted = ProcessInfo.processInfo.environment["SHAFT_DEV_CARPLAY_TALK"], names.contains(wanted),
               self.voice == nil, self.devTalked == false {
                self.devTalked = true
                self.talk(to: wanted)
            }
            #endif
        }
    }

    private func latestMap(_ names: [String]) async -> (map: ChatMap?, problem: String?)? {
        guard let client = AppDelegate.shared?.model.session?.store?.client else { return nil }
        // Until a conversation has been chosen, Main for the most recently answered voice instance.
        let conversations = conversation.map { [($0.instance, $0.ref)] } ?? names.map { ($0, ChatRef.from) }
        var replies: [AssistantItem] = []
        var problem: String?
        for (instance, ref) in conversations {
            guard !Task.isCancelled else { return nil }
            do {
                guard let items = try await Self.routeReplies(client, instance: instance, ref: ref) else {
                    problem = problem ?? "The server sent no conversation."
                    continue
                }
                replies.append(contentsOf: items)
            } catch {
                if APIError.isCancellation(error) { return nil }
                problem = problem ?? WatchTurn.describe(error)
            }
        }
        // The row names its destination, so an earlier answer's route may be offered here.
        let route = conversation?.since.flatMap { CarVoiceState.latestRoute(in: replies, since: $0) }
            ?? CarVoiceState.latestRoute(in: replies, since: nil)
        return (route ?? (problem == nil ? nil : shownMap), problem)
    }

    static func routeReplies(_ client: APIClient, instance: String, ref: ChatRef) async throws -> [AssistantItem]? {
        guard case .value(let feed, _) = try await client.feed(instance, ref: ref, watch: false) else { return nil }
        return (feed.content?.items ?? []).compactMap { item in
            if case .assistant(let reply) = item { return reply }
            return nil
        }
    }

    private func openInMaps(_ map: ChatMap) async -> Bool? {
        guard let scene, !map.isExpired,
              let url = MapLinks.apple(map, road: map.road, stops: Set(map.stops.indices), fromHere: true) else { return nil }
        return await withCheckedContinuation { result in
            scene.open(url, options: nil, completionHandler: { @Sendable success in
                CarMain.run {
                    if let shape = MapLinks.shape(url) {
                        let os = ProcessInfo.processInfo.operatingSystemVersion
                        let ios = "\(os.majorVersion).\(os.minorVersion)" + (os.patchVersion == 0 ? "" : ".\(os.patchVersion)")
                        let app = AppVersion.label(info: Bundle.main.infoDictionary) ?? "unknown"
                        NSLog("SHAFT Maps: carplay %@ opened=%@ ios=%@ app=%@", shape, success ? "yes" : "no", ios, app)
                    }
                    result.resume(returning: success)
                }
            })
        }
    }

    private func showList(_ content: CarInstances, map: ChatMap? = nil, problem: String? = nil) {
        guard let list else { return }
        let route: ChatMap? = map.flatMap { $0.isExpired ? nil : $0 }
        guard content != shownContent || route != shownMap || problem != shownProblem else { return }
        shownContent = content
        shownMap = route
        shownProblem = problem
        routeRow = nil
        switch content {
        case .instances(let names):
            NSLog("SHAFT CarPlay: list %@", names.joined(separator: ", "))
            var items = names.map { name in
                let item = CPListItem(text: name, detailText: "Talk", image: UIImage(systemName: "waveform"))
                item.accessoryType = .none
                item.handler = { @Sendable [weak self] _, done in
                    UXLog.shared.record(.control, "row", surface: .carplay)
                    CarMain.run { self?.talk(to: name) }
                    done()
                }
                return item
            }
            if let route {
                let item = CPListItem(text: "Open route in Maps", detailText: route.title, image: UIImage(systemName: "map"))
                routeRow = item
                item.handler = { @Sendable [weak self] _, done in
                    UXLog.shared.record(.control, "route", surface: .carplay)
                    CarMain.run {
                        Task {
                            guard let self, self.shownMap == route, let row = self.routeRow,
                                  let opened = await self.openInMaps(route), self.routeRow === row else { return }
                            row.setDetailText(opened ? route.title : "Could not open Maps.")
                        }
                    }
                    done()
                }
                items.insert(item, at: 0)
            }
            if let problem { items.append(retryItem(problem)) }
            list.emptyViewTitleVariants = ["No instance has voice mode on", "No voice instances"]
            list.emptyViewSubtitleVariants = ["Voice mode is an instance's setting."]
            list.updateSections(items.isEmpty ? [] : [CPListSection(items: items)])
        case .problem(let title, let subtitle):
            NSLog("SHAFT CarPlay: list empty: %@ (%@)", title, subtitle)
            list.emptyViewTitleVariants = [title]
            list.emptyViewSubtitleVariants = [subtitle]
            list.updateSections([])
        case .failed(let problem):
            list.updateSections([CPListSection(items: [retryItem(problem)])])
        case .cancelled:
            break
        }
    }

    private func retryItem(_ problem: String) -> CPListItem {
        let item = CPListItem(text: "Try Again", detailText: problem, image: nil)
        item.handler = { @Sendable [weak self] _, done in
            UXLog.shared.record(.control, "retry", surface: .carplay)
            CarMain.run { self?.reload() }
            done()
        }
        return item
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
            await other?.close(surface: .carplay)
            guard let self, self.opening, self.interface != nil else { return }
            self.opening = false
            let model = VoiceScreenModel(client: store.client, instance: instance, cid: ChatRef.fromID, inCar: true)
            model.draftOwner = store
            model.followCards(in: store.chat(instance, .from))
            self.show(model)
        }
    }

    private func show(_ model: VoiceScreenModel) {
        guard let interface, voice == nil else { return }
        loading?.cancel()
        loading = nil
        let ref = ChatRef(cid: model.cid) ?? .current
        if conversation?.instance != model.instance || conversation?.ref != ref {
            if let shownContent { showList(shownContent, problem: shownProblem) }
        }
        let controller = CarVoiceController(model: model, interface: interface, openInMaps: { [weak self] map in
            await self?.openInMaps(map)
        }) { [weak self] done in
            guard let self, self.voice === done else { return }
            self.voice = nil
            self.reload()
        }
        voice = controller
        controller.present()
        conversation = (model.instance, ref, model.startedAt)
    }
}

/// What the car's list shows: the instances with voice mode on, or why there are none to show.
enum CarInstances: Equatable {
    case instances([String])
    case problem(String, String)
    case failed(String)
    case cancelled

    @MainActor
    static func load(_ model: AppModel?) async -> CarInstances {
        guard let session = model?.session else {
            return .problem("SHAFT could not start", "Its pairing could not be read.")
        }
        guard let client = session.store?.client else { return notPaired }
        do {
            guard case .value(let list, _) = try await client.instances() else {
                return .failed("The server sent no instance list.")
            }
            return .instances(CarVoiceState.voiceInstances(list.instances))
        } catch {
            if APIError.isCancellation(error) { return .cancelled }
            return .failed(WatchTurn.describe(error))
        }
    }

    static let notPaired = CarInstances.problem("SHAFT is not paired", "It has no server to talk to yet.")

}
