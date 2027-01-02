import Foundation
import Observation

/// The app's state while paired: the client, the chat list, the outbox and the drafts. The UI holds one; `SHAFTSession`
/// makes it from the stored pairing.
@MainActor
@Observable
public final class InstancesStore {
    public private(set) var instances: [InstanceRow] = []
    public private(set) var paused: [PausedInstance] = []
    /// Artifacts (§10.9) and documents (§10.5.2) pinned to the sidebar, the last pinned first: one list for every device.
    public private(set) var pins: [SidebarPin] = []
    public var documentSearchLanding: DocumentSearchLanding?

    public func takeDocumentSearchLanding(for pinID: String) -> DocumentSearchPassage? {
        guard let landing = documentSearchLanding, landing.pinID == pinID else { return nil }
        documentSearchLanding = nil
        return landing.passage
    }
    @ObservationIgnored public var documentSearchReturn: DocumentSearchReturn?

    public func takeDocumentSearchReturn() -> DocumentSearchReturn? {
        defer { documentSearchReturn = nil }
        return documentSearchReturn
    }

    /// The server keeps pins (it lists them): Pin is offered on artifacts.
    public private(set) var pinsSupported = false
    /// The server keeps documents' pins too (it lists `sidebar_pins`): Pin is offered on documents.
    public private(set) var docPinsSupported = false
    /// Due and active reminders and whether any instance may set them (the sidebar's Reminders row); nil from a server
    /// before reminders.
    public private(set) var reminders: ReminderCounts?
    public private(set) var approvals: ApprovalCounts?
    /// Meetings being transcribed and meetings to file (the sidebar's Meetings row); nil from a server before them.
    public private(set) var meetings: MeetingCounts?
    /// What the instances wait on the operator for (the Waiting for you row); nil from a server before it.
    public private(set) var waiting: WaitingCounts?
    /// Whether the sidebar has the document archive's row.
    public private(set) var hasArchive = false
    /// Instances with something this device has not seen (§12): the app badge.
    public private(set) var badge = 0
    /// The last failure to load the list; nil once it loads again.
    public private(set) var error: APIError?
    public private(set) var loaded = false
    public private(set) var pendingNotes: [String: [PendingNote]] = [:]
    public private(set) var notesRead: [String: ReadState] = [:]
    public private(set) var noteActionError: [String: APIError] = [:]
    @ObservationIgnored private var notesGeneration: [String: Int] = [:]
    public private(set) var moving: Set<String> = []
    /// What `GET /app/v1/version` said of the server (§19), nil until asked. `.needsNewerServer` takes the session's place.
    public private(set) var compatibility: ServerCompatibility.Verdict?
    @ObservationIgnored private var compatibilityGeneration = 0
    /// Whether the server runs on this Mac (LocalServer.isThisMac), asked once per store: the pairing and its server
    /// stay the same for the store's life. A failed probe is not kept, so the next ask tries again.
    @ObservationIgnored private var thisMacProbe: Task<Bool, Never>?
    @ObservationIgnored private var orderRevisions: [String: Int] = [:]
    @ObservationIgnored private var instancesRev: OrderRevision?
    @ObservationIgnored private var listGeneration = 0
    /// Pin writes on their way: a list read meanwhile keeps the pins shown (it may predate the write).
    @ObservationIgnored private var pinning = 0
    /// Moves at the start and end of each write so overlapping reads cannot set the pins.
    @ObservationIgnored private var pinGeneration = 0
    /// A concurrent pin reply or rollback can still contain a pin that deletion removed.
    @ObservationIgnored private var deletedPins: Set<String> = []
    /// A concurrent pin reply or rollback can still contain the title from before a rename.
    @ObservationIgnored private var renamedPinTitles: [String: String] = [:]
    @ObservationIgnored private let documentStores = NSHashTable<DocumentsStore>.weakObjects()
    @ObservationIgnored private let artifactStores = NSHashTable<ArtifactsStore>.weakObjects()
    @ObservationIgnored private var migrated: Set<String> = []
    /// Created ids stay open until a successful list read checks them.
    @ObservationIgnored private var createdThreads: [String: Set<String>] = [:]
    /// Threads being ended, by instance: their sidebar rows go at once, not when the server's list next comes back
    /// without them (2026-12-15: the row lingered after End, as if the close had not worked). An end that fails
    /// brings the row back; one that succeeds keeps it hidden until a list without it lands.
    private var endingThreads: [String: Set<String>] = [:]
    /// Instances a New thread is being started for, until the server answers: the buttons show it and take no second tap.
    public private(set) var creatingThread: Set<String> = []

    @ObservationIgnored public let client: APIClient
    @ObservationIgnored public let outbox: Outbox
    @ObservationIgnored public let drafts: DraftStore
    @ObservationIgnored var receipts: ReceiptQueue?
    @ObservationIgnored private var receiptTask: Task<Void, Never>?
    /// Called when the server says this device is not paired (`401 unpaired`): the app shows its pairing screen.
    @ObservationIgnored public var onUnpaired: (@MainActor () -> Void)?
    /// Reapply the server's count to the icon even when a push changed the icon but not this store.
    @ObservationIgnored public var onBadge: (@MainActor (Int) -> Void)?
    @ObservationIgnored private var badgeKnown = false
    @ObservationIgnored private var etag: String?
    @ObservationIgnored private var seenGeneration = 0
    @ObservationIgnored private var settingsStores: [String: InstanceSettingsStore] = [:]
    public let unread: UnreadStore
    public let pageMarks: PageMarks
    /// Threads read from the disk, until the server lists them: one missing from them may be new.
    private var provisionalThreads: Set<String> = []
    /// The server has answered for the instances shown, which may have come from the disk.
    public var listConfirmed: Bool { listRead.answered }
    public private(set) var listRead = ReadState()
    @ObservationIgnored private var cachedBadge: Int?
    @ObservationIgnored private var unreadAt: [String: UnreadSignature]?
    @ObservationIgnored private var backgroundEnabled = true
    @ObservationIgnored private var unreadTask: Task<Void, Never>?
    @ObservationIgnored private var prefetchTask: Task<Void, Never>?
    @ObservationIgnored private var prefetchPending: [String: ThreadsResponse] = [:]
    @ObservationIgnored private var prefetching: String?
    @ObservationIgnored private var prefetchRequest: Task<Conditional<Feed>, Error>?
    @ObservationIgnored private var pollingPaths: [String: Int] = [:]
    public let services: ServicesStore
    public let serverRestarter: ServerRestarter
    public let claudeSignIn: ClaudeSignIn
    @ObservationIgnored private var chats: [ChatKey: ChatStore] = [:]
    @ObservationIgnored private(set) var draftWritesAllowed = true
    /// Each instance's open threads, as `GET /app/v1/threads/<n>` last answered (§3.1).
    public private(set) var threadStates: [String: ThreadsState] = [:]
    public private(set) var threadsRead: [String: ReadState] = [:]
    /// Why an instance's threads could not be read the last time (the list keeps what it had).
    public private(set) var threadsError: [String: APIError] = [:]
    /// The rail row each instance's threads were last read at: a row that moved since asks for them again.
    @ObservationIgnored private var threadsReadAt: [String: InstanceRow] = [:]
    /// The newest request per instance: an older answer arriving after a newer one is dropped.
    @ObservationIgnored private var threadsGeneration: [String: Int] = [:]
    public private(set) var heartbeats: [InstanceHeartbeat] = []
    @ObservationIgnored private var heartbeatSidebars: Set<UUID> = []
    @ObservationIgnored private var heartbeatTask: Task<Void, Never>?
    @ObservationIgnored private var heartbeatETag: String?
    @ObservationIgnored private var heartbeatDue: ContinuousClock.Instant?
    @ObservationIgnored private var pollTask: Task<Void, Never>?
    @ObservationIgnored private var pollSleep: Task<Void, Error>?
    @ObservationIgnored private var windowOnScreen = true
    @ObservationIgnored private var refreshWhenShown = false
    @ObservationIgnored let sleep: @Sendable (Duration) async throws -> Void

    public init(client: APIClient, outbox: Outbox, drafts: DraftStore,
                sleep: @escaping @Sendable (Duration) async throws -> Void = { try await Task.sleep(for: $0) }) {
        self.client = client
        self.outbox = outbox
        self.drafts = drafts
        self.sleep = sleep
        self.unread = UnreadStore(client: client)
        self.pageMarks = PageMarks(client: client)
        self.services = ServicesStore(client: client, sleep: sleep)
        self.serverRestarter = ServerRestarter(client: client, sleep: sleep)
        self.claudeSignIn = ClaudeSignIn(client: client)
        self.services.attach(to: self)
        self.serverRestarter.attach(to: self)
        outbox.sender = client
        unread.onUnpaired = { [weak self] error in self?.report(error) }
    }

    isolated deinit { flushDrafts() }

    public func flushDrafts() {
        for chat in chats.values { chat.flushDraft() }
    }

    func retireDrafts() {
        draftWritesAllowed = false
        for chat in chats.values { chat.retireDraft() }
    }

    public func retryReceipts() {
        guard receiptTask == nil, let receipts, !receipts.events.isEmpty else { return }
        receiptTask = Task { [weak self, client] in
            defer { self?.receiptTask = nil }
            await receipts.flush { instance, events in
                await client.deliverReceipts(instance, events: events)
            }
        }
    }

    func discardReceipts() {
        receiptTask?.cancel()
        receipts?.clear()
        receipts = nil
    }

    /// Load the list once (`If-None-Match`: a `304` confirms the known badge too).
    public func refresh() async {
        retryReceipts()
        defer { if !Task.isCancelled { refreshHeartbeatIfDue() } }
        let generation = seenGeneration
        let listGeneration = self.listGeneration
        let pinGeneration = self.pinGeneration
        do {
            switch try await client.instances(etag: etag) {
            case .notModified:
                guard !Task.isCancelled, generation == seenGeneration, listGeneration == self.listGeneration else { return }
                if let cachedBadge {
                    self.cachedBadge = nil
                    reportBadge(cachedBadge)
                } else if badgeKnown { onBadge?(badge) }
                if unreadAt == nil, loaded {
                    unreadAt = Self.unreadSignature(instances)
                    refreshUnread()
                }
            case .value(let answer, let etag):
                guard !Task.isCancelled, generation == seenGeneration, listGeneration == self.listGeneration, !moving.contains("instances") else { return }
                if let rev = answer.instancesRev?.counter {
                    guard rev >= (orderRevisions["instances"] ?? 0) else { return }
                    orderRevisions["instances"] = rev
                }
                // Pins read before a pin write ended may predate it: not applied, and asked for again next time
                let pinsCurrent = pinning == 0 && pinGeneration == self.pinGeneration
                self.etag = pinsCurrent ? etag : nil
                if instancesRev != answer.instancesRev {
                    threadsReadAt.removeAll()
                    instancesRev = answer.instancesRev
                }
                if !heartbeatSidebars.isEmpty {
                    let running = Set(answer.instances.filter { $0.state == "in a cycle" }.map(\.name))
                    if instances.contains(where: { $0.state == "in a cycle" && !running.contains($0.name) }) {
                        heartbeatDue = nil
                    }
                }
                let unreadCounts = Self.unreadSignature(answer.instances)
                let unreadChanged = unreadAt != unreadCounts
                unreadAt = unreadCounts
                cachedBadge = nil
                if instances != answer.instances { instances = answer.instances }
                if unreadChanged { refreshUnread() }
                let paused = answer.paused ?? []
                if self.paused != paused { self.paused = paused }
                if reminders != answer.reminders { reminders = answer.reminders }
                if approvals != answer.approvals { approvals = answer.approvals }
                if meetings != answer.meetings { meetings = answer.meetings }
                if waiting != answer.waiting { waiting = answer.waiting }
                if hasArchive != (answer.archive == true) { hasArchive = answer.archive == true }
                if pinsCurrent {
                    let pins = answer.sidebarPins ?? answer.pins ?? []
                    let pinsSupported = answer.sidebarPins != nil || answer.pins != nil
                    let docPinsSupported = answer.sidebarPins != nil
                    if self.pins != pins { self.pins = pins }
                    if self.pinsSupported != pinsSupported { self.pinsSupported = pinsSupported }
                    if self.docPinsSupported != docPinsSupported { self.docPinsSupported = docPinsSupported }
                }
                reportBadge(answer.badge)
            }
            if !loaded { loaded = true }
            if !listRead.confirmed { listRead.succeed() }
            if error != nil { error = nil }
            await pageMarks.retryPending()
        } catch {
            guard !Task.isCancelled, let error = APIError.from(error) else { return }
            if listRead.failure != error.message { listRead.fail(error) }
            report(error)
        }
    }

    /// Pin an artifact to the sidebar, or unpin it (§10.9). The sidebar shows it at once; the server's answer is the
    /// list from then on, and a refusal puts the list back and says why.
    @discardableResult
    public func setPin(_ instance: String, slug: String, title: String, version: String, pinned: Bool) async -> Bool {
        await setPin(SidebarPin(instance: instance, slug: slug, title: title, version: version), pinned: pinned)
    }

    /// Pin a document to the sidebar, or unpin it (§10.5.2), as an artifact (setPin).
    @discardableResult
    public func setDocPin(_ instance: String, path: String, pinned: Bool) async -> Bool {
        var pin = SidebarPin(instance: instance, document: path)
        pin.title = knownDocumentTitle(instance, path: path) ?? pin.title
        return await setPin(pin, pinned: pinned)
    }

    /// Pin or unpin what `pin` names, whichever its kind.
    @discardableResult
    public func setPin(_ pin: SidebarPin, pinned: Bool) async -> Bool {
        let was = pins.firstIndex { $0.id == pin.id }
        if pinned, was == nil { pins.insert(pin, at: 0) }
        if !pinned, let was { pins.remove(at: was) }
        return await withPinWrite {
            do {
                let answer = switch pin.kind {
                case .artifact: try await client.setPin(pin.instance, slug: pin.slug, pinned: pinned)
                case .document: try await client.setDocPin(pin.instance, path: pin.path ?? "", pinned: pinned)
                }
                adoptPins(answer.shown, documents: answer.sidebarPins != nil)
                return true
            } catch {
                // Only this pin goes back as it was: another write meanwhile keeps its own result
                if pinned, was == nil { pins.removeAll { $0.id == pin.id } }
                if !pinned, let was, !deletedPins.contains(pin.id), !pins.contains(where: { $0.id == pin.id }) {
                    var restored = pin
                    restored.title = renamedPinTitles[pin.id] ?? pin.title
                    pins.insert(restored, at: min(was, pins.count))
                }
                if let error = APIError.from(error) { report(error) }
                return false
            }
        }
    }

    func withPinWrite<T>(_ write: @MainActor () async throws -> T) async rethrows -> T {
        pinning += 1
        pinGeneration += 1
        defer {
            pinning -= 1
            pinGeneration += 1
            if pinning == 0 {
                deletedPins.removeAll()
                renamedPinTitles.removeAll()
            }
            etag = nil
        }
        return try await write()
    }

    private func adoptPins(_ updated: [SidebarPin], documents: Bool) {
        if pinning == 1 {
            pins = updated.filter { !deletedPins.contains($0.id) }.map { pin in
                var pin = pin
                pin.title = renamedPinTitles[pin.id] ?? pin.title
                return pin
            }
        }
        pinsSupported = true
        docPinsSupported = documents
    }

    func forgetArtifactPin(_ instance: String, slug: String, pins updated: PinsResponse?) {
        let id = "\(instance)/\(slug)"
        deletedPins.insert(id)
        pins.removeAll { $0.id == id }
        if let updated { adoptPins(updated.shown, documents: updated.sidebarPins != nil) }
    }

    public func trackArtifactTitles(in artifacts: ArtifactsStore) {
        artifactStores.add(artifacts)
    }

    func adoptArtifactRename(_ answer: ArtifactRename, from source: ArtifactsStore) {
        let updated = PinsResponse(pins: answer.pins, sidebarPins: answer.sidebarPins)
        let id = "\(source.instance)/\(answer.slug)"
        adoptRenamedPin(id, title: answer.title, updated: updated)
        for artifacts in artifactStores.allObjects where artifacts !== source && artifacts.instance == source.instance {
            artifacts.adoptArtifactTitle(answer.title, slug: answer.slug)
        }
    }

    public func trackDocumentTitles(in docs: DocumentsStore) {
        documentStores.add(docs)
    }

    public func knownDocumentTitle(_ instance: String, path: String) -> String? {
        documentStores.allObjects.lazy.filter { $0.instance == instance }.compactMap { $0.knownTitle(of: path) }.first
    }

    func adoptDocumentRename(_ answer: DocumentRename, from source: DocumentsStore) {
        let updated = PinsResponse(pins: answer.pins, sidebarPins: answer.sidebarPins)
        let id = SidebarPin(instance: source.instance, document: answer.path).id
        adoptRenamedPin(id, title: answer.title, updated: updated)
        for docs in documentStores.allObjects where docs !== source && docs.instance == source.instance {
            docs.adoptDocumentTitle(answer.title, path: answer.path)
        }
    }

    private func adoptRenamedPin(_ id: String, title: String, updated: PinsResponse) {
        renamedPinTitles[id] = title
        adoptPins(updated.shown, documents: updated.sidebarPins != nil)
        if let index = pins.firstIndex(where: { $0.id == id }) {
            pins[index].title = title
        }
    }

    public func isPinned(_ instance: String, slug: String) -> Bool {
        pins.contains { $0.kind == .artifact && $0.instance == instance && $0.slug == slug }
    }

    /// The document at `path` (inside notes/docs/) is pinned to the sidebar (§10.5.2).
    public func isPinned(_ instance: String, document path: String) -> Bool {
        pins.contains { $0.kind == .document && $0.instance == instance && $0.path == path }
    }

    public func resume(_ name: String) async {
        await setPaused(name, false)
    }

    /// Settings → Instances' Pause: a running cycle is asked to stop at its next turn (§9).
    public func pause(_ name: String) async {
        await setPaused(name, true)
    }

    private func setPaused(_ name: String, _ paused: Bool) async {
        do {
            _ = try await client.setPaused(name, paused: paused)
            await refresh()
        } catch {
            guard let error = APIError.from(error) else { return }
            report(error)
        }
    }

    /// The server runs on this Mac (LocalServer.isThisMac): a folder picked here is the server's folder. A yes is kept for
    /// the store's life; a no is asked again next time (the server may only have been restarting).
    public func serverIsThisMac() async -> Bool {
        let probe = thisMacProbe ?? Task { [client] in await LocalServer.isThisMac(client) }
        thisMacProbe = probe
        let yes = await probe.value
        if !yes, thisMacProbe == probe { thisMacProbe = nil }
        return yes
    }

    /// Ask the server whether it speaks the `/app/v1` this app needs (§19): once per session, and again after the server
    /// was updated. An older answer arriving after a newer request is dropped.
    public func checkCompatibility() async {
        compatibilityGeneration += 1
        let generation = compatibilityGeneration
        let result: Result<ServerVersion, APIError>
        do {
            result = .success(try await client.version())
        } catch {
            guard let error = APIError.from(error) else { return }
            if error.isUnpaired { report(error) }
            result = .failure(error)
        }
        guard generation == compatibilityGeneration else { return }
        compatibility = ServerCompatibility.verdict(result)
    }

    /// Each visible, active sidebar shares the list poll. Leaving the last one cancels its request.
    public func setHeartbeatSidebar(_ id: UUID, visible: Bool) {
        if visible {
            heartbeatSidebars.insert(id)
            if loaded { refreshHeartbeatIfDue() }
        } else {
            heartbeatSidebars.remove(id)
            if heartbeatSidebars.isEmpty { cancelHeartbeat() }
        }
    }

    private func cancelHeartbeat() {
        heartbeatTask?.cancel()
        heartbeatTask = nil
        heartbeatDue = nil
    }

    private func refreshHeartbeatIfDue() {
        let now = ContinuousClock.now
        guard !heartbeatSidebars.isEmpty, heartbeatTask == nil, heartbeatDue.map({ $0 <= now }) ?? true else { return }
        heartbeatDue = now.advanced(by: .seconds(60))
        heartbeatTask = Task { [weak self, client, heartbeatETag] in
            let answer = try? await client.heartbeat(etag: heartbeatETag)
            guard !Task.isCancelled, let self else { return }
            if case .value(let response, let etag) = answer {
                self.heartbeatETag = etag
                if self.heartbeats != response.instances { self.heartbeats = response.instances }
            }
            self.heartbeatTask = nil
            // A cycle may have ended while the request was in flight.
            if self.heartbeatDue == nil { self.refreshHeartbeatIfDue() }
        }
    }

    private static func unreadSignature(_ rows: [InstanceRow]) -> [String: UnreadSignature] {
        Dictionary(uniqueKeysWithValues: rows.map { row in
            (row.name, UnreadSignature(unread: row.unread, main: row.unreadMain, threads: row.unreadThreads,
                                       last: row.unread || row.unreadMain == true || (row.unreadThreads ?? 0) > 0
                                           ? row.last : nil))
        })
    }

    private struct UnreadSignature: Equatable {
        let unread: Bool
        let main: Bool?
        let threads: Int?
        let last: Date?
    }

    private func refreshUnread() {
        guard backgroundEnabled, pollTask?.isCancelled == false || client.cache != nil else { return }
        unreadTask?.cancel()
        unreadTask = Task { [unread] in await unread.refresh() }
    }

    func restoreResponses() async {
        guard client.cache != nil, !loaded else { return }
        let generation = listGeneration
        let seen = seenGeneration
        let pinsGeneration = pinGeneration
        guard let cached = await client.cachedValue("/app/v1/instances", as: InstancesResponse.self),
              !Task.isCancelled, !loaded, generation == listGeneration, seen == seenGeneration,
              pinning == 0, pinsGeneration == pinGeneration else { return }
        instances = cached.value.instances
        paused = cached.value.paused ?? []
        reminders = cached.value.reminders
        approvals = cached.value.approvals
        meetings = cached.value.meetings
        waiting = cached.value.waiting
        hasArchive = cached.value.archive == true
        pins = cached.value.sidebarPins ?? cached.value.pins ?? []
        pinsSupported = cached.value.sidebarPins != nil || cached.value.pins != nil
        docPinsSupported = cached.value.sidebarPins != nil
        etag = cached.etag
        cachedBadge = cached.value.badge
        loaded = true
        await withTaskGroup(of: Void.self) { group in
            for row in instances {
                group.addTask { await self.restoreThreads(row.name) }
            }
        }
    }

    private func restoreThreads(_ name: String) async {
        guard threadStates[name] == nil,
              let cached = await client.cachedValue("/app/v1/threads/\(name)", as: ThreadsResponse.self),
              !Task.isCancelled, threadStates[name] == nil else { return }
        provisionalThreads.insert(name)
        threadStates[name] = .loaded(cached.value)
    }

    /// Keep the Dock badge current when the Mac window is off screen.
    public func setWindowOnScreen(_ shown: Bool) {
        guard windowOnScreen != shown else { return }
        windowOnScreen = shown
        refreshWhenShown = shown
        pollSleep?.cancel()
    }

    /// Poll the list (§3) and the threads of each instance whose row moved.
    public func start(every interval: Duration = .seconds(4)) {
        guard pollTask?.isCancelled != false else { return }
        backgroundEnabled = true
        unreadAt = nil
        pollTask = Task { [weak self, sleep, previous = pollTask] in
            // A stop followed immediately by start must let the cancelled request unwind.
            await previous?.value
            guard !Task.isCancelled else { return }
            await self?.restoreResponses()
            await self?.unread.restore()
            while !Task.isCancelled {
                guard let self else { return }
                self.refreshWhenShown = false
                await self.refresh()
                guard !Task.isCancelled else { return }
                await self.refreshMovedThreads()
                while !Task.isCancelled, !self.refreshWhenShown {
                    let delay = self.windowOnScreen ? interval : .seconds(15)
                    let sleeping = Task { try await sleep(delay) }
                    self.pollSleep = sleeping
                    let result = await sleeping.result
                    self.pollSleep = nil
                    if !sleeping.isCancelled {
                        guard case .success = result else { return }
                        break
                    }
                }
            }
        }
    }

    public func stop() {
        flushDrafts()
        backgroundEnabled = false
        services.stop()
        cancelHeartbeat()
        pollTask?.cancel()
        pollSleep?.cancel()
        pollSleep = nil
        unreadTask?.cancel()
        unreadTask = nil
        prefetchTask?.cancel()
        prefetchTask = nil
        prefetchRequest?.cancel()
        prefetchRequest = nil
        prefetchPending.removeAll()
        prefetching = nil
    }

    /// Wait for a stopped poll before polling with a replacement store.
    public func waitForStoppedListPoll() async {
        if let pollTask, pollTask.isCancelled { await pollTask.value }
    }

    public func row(_ name: String) -> InstanceRow? {
        instances.first { $0.name == name }
    }

    /// The store of `name`'s conversation `ref` (one per conversation, kept while the app runs); `.current` is the one
    /// chat of a server before threads. An earlier chat is kept too: a thread that ended while on screen resolves to
    /// `.earlier`, and the screen asks for its store again at every redraw. A new, never started store each time left
    /// it on "Loading the chat…" for good (2026-12-04). Earlier chats pushed from Earlier chats use `archivedChat`.
    public func chat(_ name: String, _ ref: ChatRef = .current) -> ChatStore {
        let key = ChatKey(instance: name, ref: ref)
        if let store = chats[key] { return store }
        flushDrafts()
        let store = ChatStore(instance: name, ref: ref, owner: self)
        chats[key] = store
        return store
    }

    func appendVoiceDraft(_ text: String, instance: String, cid: String?) throws {
        let ref = ChatRef(cid: cid) ?? .current
        try chat(instance, ref).appendVoiceDraft(text)
    }

    /// Queue a document selection in the visible writable conversation, or in this instance's Main.
    @discardableResult
    public func addDocumentQuote(_ selection: String, path: String, instance: String,
                                 visible: ChatStore?) -> ChatRef? {
        let text = selection.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return nil }
        let target: ChatStore
        if let visible, visible.instance == instance, !visible.isEarlier, visible.content?.archived != true,
           resolve(instance, visible.ref) == visible.ref {
            target = visible
        } else {
            target = chat(instance, defaultRef(instance))
        }
        target.addQuote(text, doc: path)
        return target.ref
    }

    /// One settings store per instance, shared by every screen in this session.
    public func settings(_ name: String) -> InstanceSettingsStore {
        if let store = settingsStores[name] { return store }
        let store = InstanceSettingsStore(instance: name, owner: self)
        settingsStores[name] = store
        return store
    }

    /// A store for an earlier chat (`cid`), not kept.
    public func archivedChat(_ name: String, cid: String) -> ChatStore {
        ChatStore(instance: name, ref: .earlier(cid), owner: self)
    }

    // MARK: Threads (§3.1)

    /// What the app knows of an instance's threads.
    public enum ThreadsState: Equatable, Sendable {
        /// Not read yet (or every read failed): the app shows the current chat meanwhile.
        case unknown
        /// The server answered `404` for `/threads`: a server before threads, one chat per instance, as before.
        case unsupported
        case loaded(ThreadsResponse)
    }

    public func threadsState(_ name: String) -> ThreadsState { threadStates[name] ?? .unknown }

    /// The instance's open threads and From feed, once read; nil before, and from a server before threads.
    /// Threads being ended are left out: their rows leave the sidebar as soon as End is chosen.
    public func threads(_ name: String) -> ThreadsResponse? {
        guard case .loaded(var answer) = threadsState(name) else { return nil }
        if let ending = endingThreads[name], !ending.isEmpty { answer.threads.removeAll { ending.contains($0.id) } }
        return answer
    }

    /// The sidebar row of `id` goes now, while its end is asked (§7.3).
    func beginEnding(_ name: String, _ id: String) {
        endingThreads[name, default: []].insert(id)
    }

    /// The end of `id` came back: refused, the row comes back; ended, it stays hidden until a list without it lands.
    func finishEnding(_ name: String, _ id: String, ended: Bool) {
        guard !ended else { return }
        endingThreads[name]?.remove(id)
    }

    /// Reopening may race the list read that was going to remove an ended thread.
    func finishReopening(_ name: String, _ id: String) async {
        endingThreads[name]?.remove(id)
        createdThreads[name, default: []].insert(id)
        await refreshThreads(name)
    }

    /// An untargeted navigation opens Main. Only a confirmed server before threads uses the legacy current chat.
    public func defaultRef(_ name: String) -> ChatRef {
        threadsState(name) == .unsupported ? .current : .from
    }

    /// A named thread that is no longer open retains its identity as a read-only earlier chat.
    public func resolve(_ name: String, _ ref: ChatRef?) -> ChatRef {
        guard let ref else { return defaultRef(name) }
        switch (ref, threadsState(name)) {
        case (.earlier(let cid), .loaded(let answer)):
            return answer.threads.contains { $0.id == cid } ? .thread(cid) : ref
        case (.earlier, _): return ref
        case (.current, .unsupported): return .current
        case (.current, _): return .from
        case (.thread, .unsupported), (.from, .unsupported): return .current
        case (.thread(let cid), .loaded(let answer)):
            let open = answer.threads.contains { $0.id == cid } || createdThreads[name]?.contains(cid) == true
            return open || provisionalThreads.contains(name) ? ref : .earlier(cid)
        case (.thread, .unknown), (.from, _): return ref
        }
    }

    /// Detect support and refresh the ordered list. Historical data adoption runs separately, once per instance.
    public func refreshThreads(_ name: String) async {
        guard !moving.contains(name) else { return }
        let generation = (threadsGeneration[name] ?? 0) + 1
        threadsGeneration[name] = generation
        let row = row(name)
        do {
            let answer = try await client.threads(name)
            guard !Task.isCancelled, threadsGeneration[name] == generation else { return }
            provisionalThreads.remove(name)
            migrateHistoricalCurrent(name, answer: answer)
            createdThreads[name] = nil
            if let ending = endingThreads[name] {
                // A list read before the end landed may still hold the thread: it stays hidden while it is listed.
                endingThreads[name] = ending.filter { id in answer.threads.contains { $0.id == id } }
            }
            threadStates[name] = .loaded(answer)
            threadsError[name] = nil
            threadsRead[name, default: ReadState()].succeed()
            threadsReadAt[name] = row
            schedulePrefetch(name, answer: answer)
        } catch {
            guard !Task.isCancelled, let apiError = APIError.from(error), threadsGeneration[name] == generation else { return }
            if apiError.status == 404, apiError.code == "not_found", row != nil, listConfirmed,
               threads(name) == nil || provisionalThreads.contains(name) {
                // An instance only the disk still lists was deleted: its 404 says nothing of the server's age.
                provisionalThreads.remove(name)
                restoreLegacyCurrent(name)
                threadStates[name] = .unsupported
                threadsError[name] = nil
                threadsRead[name] = nil
                threadsReadAt[name] = row
                await client.cache?.remove("/app/v1/threads/\(name)")
            } else {
                threadsRead[name, default: ReadState()].fail(apiError)
                threadsError[name] = apiError
                if apiError.isUnpaired { report(apiError) }
            }
        }
    }

    private struct PrefetchRow {
        let ref: ChatRef
        let unread: Bool
        let last: Date?
        let updated: Date?
        let created: Date?

        var stamp: String {
            "\(last?.timeIntervalSince1970.description ?? "")/\(updated?.timeIntervalSince1970.description ?? "")"
        }
    }

    private func prefetchRows(_ answer: ThreadsResponse) -> [PrefetchRow] {
        let rows = answer.threads.map {
            PrefetchRow(ref: .thread($0.id), unread: $0.unread, last: $0.last, updated: $0.updated, created: $0.created)
        } + [PrefetchRow(ref: .from, unread: answer.from.unread, last: answer.from.last, updated: nil, created: nil)]
        return rows.sorted {
            if $0.unread != $1.unread { return $0.unread }
            return ($0.updated ?? $0.last ?? $0.created ?? .distantPast) > ($1.updated ?? $1.last ?? $1.created ?? .distantPast)
        }
    }

    func feedStamp(_ name: String, ref: ChatRef, feed: Feed) -> String? {
        guard !provisionalThreads.contains(name), let answer = threads(name),
              let row = prefetchRows(answer).first(where: { $0.ref == ref }),
              row.last == feed.content?.last else { return nil }
        return row.stamp
    }

    private func schedulePrefetch(_ name: String, answer: ThreadsResponse) {
        guard backgroundEnabled, client.cache != nil, !Task.isCancelled else { return }
        prefetchPending[name] = answer
        guard prefetchTask == nil else { return }
        prefetchTask = Task { [weak self] in
            guard let self else { return }
            while !Task.isCancelled, let (name, answer) = self.prefetchPending.first {
                self.prefetchPending[name] = nil
                await self.prefetch(name, answer: answer)
            }
            if !Task.isCancelled { self.prefetchTask = nil }
        }
    }

    func prefetch(_ name: String, answer: ThreadsResponse) async {
        guard let cache = client.cache else { return }
        let candidates = prefetchRows(answer).filter {
            pollingPaths[APIClient.feedPath(name, $0.ref)] == nil
        }.prefix(4)
        for row in candidates {
            guard !Task.isCancelled else { return }
            let path = APIClient.feedPath(name, row.ref)
            guard pollingPaths[path] == nil else { continue }
            let cached = await cache.decoded(path, as: Feed.self)
            guard !Task.isCancelled else { return }
            guard pollingPaths[path] == nil else { continue }
            if cached?.feedStamp == row.stamp { continue }
            if let cached, cached.feedStamp == nil, row.updated == nil, cached.value.content?.last == row.last { continue }
            prefetching = path
            let held = cached?.value
            let request = Task { [client] in
                try await client.requestFeed(name, ref: row.ref, since: held?.version, live: held?.live,
                                             wait: 0, all: false, watch: false, at: Date(), prefetch: true)
            }
            prefetchRequest = request
            do {
                let response = try await request.value
                guard !Task.isCancelled else { return }
                if pollingPaths[path] == nil, !request.isCancelled {
                    let feed: Feed?
                    switch response {
                    case .notModified: feed = held
                    case .value(let answer, _): feed = answer.partial ? held?.merging(answer) : answer
                    }
                    if let feed, feed.reply == nil, feed.live.isEmpty, !feed.partial, feed.content != nil,
                       let data = await Self.encodeFeed(feed) {
                        guard !Task.isCancelled else { return }
                        if pollingPaths[path] == nil, !request.isCancelled {
                            await cache.store(data, etag: nil, feedStamp: row.stamp, for: path)
                        }
                    }
                }
            } catch {
                guard !Task.isCancelled else { return }
                if !request.isCancelled, pollingPaths[path] == nil, let error = APIError.from(error),
                   error.status == 401 || error.status == 404 {
                    await cache.remove(path)
                    if error.isUnpaired { report(error) }
                }
            }
            guard !Task.isCancelled else { return }
            prefetching = nil
            prefetchRequest = nil
        }
    }

    func beginFeed(_ name: String, ref: ChatRef) {
        let path = APIClient.feedPath(name, ref)
        pollingPaths[path, default: 0] += 1
        if prefetching == path { prefetchRequest?.cancel() }
    }

    func endFeed(_ name: String, ref: ChatRef) {
        let path = APIClient.feedPath(name, ref)
        guard let count = pollingPaths[path] else { return }
        pollingPaths[path] = count > 1 ? count - 1 : nil
    }

    nonisolated static func encodeFeed(_ feed: Feed) async -> Data? {
        try? SHAFTJSON.encoder().encode(feed)
    }

    /// Read the threads of each instance whose rail row moved since its threads were read (a reply, a new line, a
    /// thread more or less), or that were never read; `all`: of every instance (pull to refresh). A server before
    /// threads is asked once per instance.
    public func refreshMovedThreads(all: Bool = false) async {
        // Each instance on its own, all at once: one after another, a phone paid two round trips per instance in turn.
        await withTaskGroup(of: Void.self) { group in
            for row in instances {
                group.addTask { await self.refreshMoved(row, all: all) }
            }
        }
    }

    private func refreshMoved(_ row: InstanceRow, all: Bool) async {
        async let notes: Void = refreshNotes(row.name)      // beside the threads, which never wait for it
        if threadsState(row.name) != .unsupported,
           all || threadsReadAt[row.name] != row || threadsError[row.name] != nil {
            await refreshThreads(row.name)
        }
        await notes
    }

    /// Something moved in one of `name`'s conversations (a send, a reply, a thread ended or renamed): read its threads
    /// again, when it has them.
    func threadsMoved(_ name: String) {
        guard case .loaded = threadsState(name) else { return }
        Task { await refreshThreads(name) }
    }

    /// Start a thread (§7.7): it ends no other. Returns its identity even if the list refresh fails; nil when refused,
    /// or while one is already being started for `name` (a second tap). `opened` gets it as soon as the server made it,
    /// before the list is read again: the screen shows the thread after one round trip, not two (the read stays here,
    /// awaited, and `createdThreads` keeps the thread open until it lands).
    /// `group`: the operator's group it starts in; gone meanwhile, no thread is made and `refused` gets why.
    @discardableResult
    public func newThread(_ name: String, title: String? = nil, fork: ThreadFork? = nil, group: String? = nil,
                          opened: @MainActor (ChatRef) -> Void = { _ in },
                          refused: @MainActor (APIError) -> Void = { _ in }) async -> ChatRef? {
        await openCreatedThread(name, opened: opened, group: group, refused: refused) {
            try await client.newThread(name, title: title, fork: fork, group: group).chat.id
        }
    }

    @discardableResult
    public func openCowork(_ name: String, opened: @MainActor (ChatRef) -> Void = { _ in }) async -> ChatRef? {
        await openCreatedThread(name, opened: opened) {
            try await client.coworkThread(instance: name).id
        }
    }

    private func openCreatedThread(_ name: String, opened: @MainActor (ChatRef) -> Void,
                                   group: String? = nil, refused: @MainActor (APIError) -> Void = { _ in },
                                   create: @MainActor () async throws -> String) async -> ChatRef? {
        guard !creatingThread.contains(name) else { return nil }
        TransitionClock.begin("new thread")
        creatingThread.insert(name)
        do {
            let id = try await create()
            creatingThread.remove(name)
            createdThreads[name, default: []].insert(id)
            threadsGeneration[name, default: 0] += 1
            let ref = ChatRef.thread(id)
            opened(ref)
            await refreshThreads(name)
            return ref
        } catch {
            creatingThread.remove(name)
            TransitionClock.cancel()
            guard let apiError = APIError.from(error) else { return nil }
            guard group != nil, !apiError.isUnpaired else {
                report(apiError)
                return nil
            }
            refused(apiError)
            await refreshThreads(name)
            return nil
        }
    }

    /// Keep a server-created thread (e.g. a dedicated artifact thread) open until the thread list refresh includes it.
    public func adoptThread(_ name: String, _ ref: ChatRef) {
        guard case .thread(let id) = ref, threadsState(name) != .unsupported else { return }
        if case .loaded(let answer) = threadsState(name), answer.threads.contains(where: { $0.id == id }) {
            threadsMoved(name)
            return
        }
        createdThreads[name, default: []].insert(id)
        threadsGeneration[name, default: 0] += 1
        Task { await refreshThreads(name) }
    }

    /// Historical untargeted data is adopted once. New writes always have an explicit destination.
    private func migrateHistoricalCurrent(_ name: String, answer: ThreadsResponse) {
        guard !migrated.contains(name) else { return }
        // Historical sends without cid targeted the newest thread. Pin before moving any draft files.
        let destination = answer.newest?.id ?? ChatRef.fromID
        outbox.adoptCurrent(name, into: destination)
        if adoptCurrent(name, into: destination) { migrated.insert(name) }
    }

    public func refreshNotes(_ name: String) async {
        let generation = (notesGeneration[name] ?? 0) + 1
        notesGeneration[name] = generation
        let notes: [PendingNote]
        do {
            notes = try await client.notes(name).notes ?? []
            guard !Task.isCancelled, notesGeneration[name] == generation else { return }
        } catch {
            guard !Task.isCancelled, notesGeneration[name] == generation,
                  let error = APIError.from(error) else { return }
            guard error.status == 404 else {
                if notesRead[name]?.failure != error.message { notesRead[name, default: ReadState()].fail(error) }
                if error.isUnpaired { report(error) }
                return
            }
            notes = []                          // a server without the route has no notes waiting
        }
        if pendingNotes[name] != notes { pendingNotes[name] = notes }
        if notesRead[name]?.confirmed != true { notesRead[name, default: ReadState()].succeed() }
    }

    public func cancelNote(_ name: String, note: PendingNote) async {
        guard note.cancellable == true, note.mid != nil || note.file != nil else { return }
        noteActionError[name] = nil
        do {
            _ = try await client.uncycle(name, mid: note.mid, file: note.file)
            await refreshNotes(name)
        } catch {
            if let error = APIError.from(error) { noteActionError[name] = error }
        }
    }

    /// Pin a thread to the top of its instance's threads, or unpin it, for every device (§3.1). The row moves at once;
    /// the server's answer (the threads as it lists them: pinned first, the last pinned on top, the rest by last
    /// update) replaces the list. One change per list at a time: a poll in flight cannot undo the optimistic order.
    public func setThreadPin(_ name: String, id: String, pinned: Bool) async {
        guard case .loaded(var answer) = threadsState(name), id != ChatRef.fromID,
              let index = answer.threads.firstIndex(where: { $0.id == id }), !moving.contains(name),
              answer.threads[index].isPinned != pinned else { return }
        let previous = answer
        var item = answer.threads.remove(at: index)
        item.pinned = pinned
        item.movable = !pinned && item.event?.upcoming() != true
        answer.threads.insert(item, at: pinned ? 0 : ThreadsResponse.unpinnedPlace(of: item, in: answer.threads,
                                                                                   handOrdered: answer.isHandOrdered))
        if let error = await changeThreads(name, optimistic: answer, previous: previous, {
            try await self.client.pinThread(name, id: id, pinned: pinned)
        }) { report(error) }
    }

    /// Move an unpinned thread right below `after` (nil: to the top of the unpinned ones), for every device (§3.1). The
    /// row moves at once; the server's answer replaces the list. From the first move the unpinned threads keep the
    /// order they were dragged into (new ones on top) until Sort by Last Update.
    public func moveThread(_ name: String, id: String, after: String?) async {
        guard case .loaded(var answer) = threadsState(name), id != after, !moving.contains(name),
              let index = answer.threads.firstIndex(where: { $0.id == id }), answer.threads[index].movable == true
        else { return }
        let previous = answer
        let item = answer.threads.remove(at: index)
        let top = answer.threads.firstIndex { $0.movable == true } ?? answer.threads.count
        let target = after.flatMap { anchor in
            answer.threads.firstIndex { $0.id == anchor && $0.movable == true }.map { $0 + 1 }
        } ?? top
        answer.threads.insert(item, at: target)
        answer.order = "hand"
        if let error = await changeThreads(name, optimistic: answer, previous: previous, {
            try await self.client.moveThread(name, id: id, after: after)
        }) { report(error) }
    }

    /// Sort by Last Update: the unpinned threads follow their last update again, on every device (§3.1).
    public func sortThreadsByUpdate(_ name: String) async {
        guard case .loaded(let answer) = threadsState(name), answer.isHandOrdered, !moving.contains(name) else { return }
        if let error = await changeThreads(name, optimistic: answer, previous: answer, {
            try await self.client.sortThreadsByUpdate(name)
        }) { report(error) }
    }

    // MARK: The operator's groups of threads (§3.2)

    /// The server has groups: their commands show.
    public func supportsGroups(_ name: String) -> Bool { threads(name)?.groups != nil }

    /// A new group, last of the instance's, with the thread `cid` in it when one is given. Shown once the server made
    /// it: its id is the server's. This and the changes below answer why the server refused, nil when it did not: for
    /// an alert where the change was asked, since the next poll clears `error`.
    @discardableResult
    public func createGroup(_ name: String, title: String, assigning cid: String? = nil) async -> APIError? {
        await changeGroups(name, { _ in true }) {
            try await self.client.createGroup(name, name: title, cid: cid).threads
        }
    }

    @discardableResult
    public func renameGroup(_ name: String, id: String, title: String) async -> APIError? {
        await changeGroups(name, { answer in
            guard let index = answer.groups?.firstIndex(where: { $0.id == id }) else { return true }
            answer.groups?[index].name = title.trimmingCharacters(in: .whitespacesAndNewlines)
            return true
        }) { try await self.client.renameGroup(name, id: id, name: title) }
    }

    /// `offset` −1 up, 1 down; nothing at either end.
    @discardableResult
    public func moveGroup(_ name: String, id: String, by offset: Int) async -> APIError? {
        var after: String?
        return await changeGroups(name, { answer in
            guard var groups = answer.groups, let index = groups.firstIndex(where: { $0.id == id }),
                  offset != 0, groups.indices.contains(index + offset) else { return false }
            groups.insert(groups.remove(at: index), at: index + offset)
            after = index + offset == 0 ? nil : groups[index + offset - 1].id
            answer.groups = groups
            return true
        }) { try await self.client.moveGroup(name, id: id, after: after) }
    }

    /// The group goes; its threads stay, in their own sections.
    @discardableResult
    public func deleteGroup(_ name: String, id: String) async -> APIError? {
        await changeGroups(name, { answer in
            answer.groups?.removeAll { $0.id == id }
            for index in answer.threads.indices where answer.threads[index].groupID == id {
                answer.threads[index].groupID = nil
            }
            return true
        }) { try await self.client.deleteGroup(name, id: id) }
    }

    /// Put a thread in a group, instead of the one it was in (nil: in none). Nothing else of it changes.
    @discardableResult
    public func assignThread(_ name: String, id: String, group: String?) async -> APIError? {
        await changeGroups(name, { answer in
            guard let index = answer.threads.firstIndex(where: { $0.id == id }) else { return true }
            guard answer.threads[index].groupID != group else { return false }
            answer.threads[index].groupID = group
            return true
        }) { try await self.client.assignThread(name, id: id, group: group) }
    }

    /// `edit` draws the change at once; it answers false when there is nothing to change. A change of the same list
    /// under way (a pin, another move) is waited for: what the operator typed is never dropped.
    private func changeGroups(_ name: String, _ edit: (inout ThreadsResponse) -> Bool,
                              _ request: @escaping () async throws -> ThreadsResponse) async -> APIError? {
        while moving.contains(name) {
            guard (try? await Task.sleep(for: .milliseconds(50))) != nil else { return nil }
        }
        guard case .loaded(let previous) = threadsState(name), previous.groups != nil else { return nil }
        var answer = previous
        guard edit(&answer) else { return nil }
        let failure = await changeThreads(name, optimistic: answer, previous: previous, request)
        if let failure, failure.isUnpaired { report(failure) }
        return failure
    }

    /// One change of an instance's threads list at a time: shown at once (`optimistic`), replaced by the server's
    /// answer, put back (`previous`) when it fails; then read once more, as a pin change does. Answers why it failed, for the
    /// caller to show.
    private func changeThreads(_ name: String, optimistic: ThreadsResponse, previous: ThreadsResponse,
                               _ request: @escaping () async throws -> ThreadsResponse) async -> APIError? {
        var failure: APIError?
        moving.insert(name)
        threadsGeneration[name, default: 0] += 1
        threadStates[name] = .loaded(optimistic)
        do {
            let response = try await request()
            moving.remove(name)
            threadsGeneration[name, default: 0] += 1
            threadStates[name] = .loaded(response)
        } catch {
            moving.remove(name)
            threadStates[name] = .loaded(previous)
            failure = APIError.from(error)
        }
        // Read once more: a poll held off meanwhile (another device's change) may hold a newer list than this answer,
        // and recording the instance row as read would keep it from ever being fetched.
        await refreshThreads(name)
        return failure
    }

    public func moveInstance(_ name: String, after: String?) async {
        guard let index = instances.firstIndex(where: { $0.name == name }), name != after,
              !moving.contains("instances") else { return }
        let previous = instances
        let item = instances.remove(at: index)
        let target = after.flatMap { anchor in instances.firstIndex { $0.name == anchor }.map { $0 + 1 } } ?? 0
        instances.insert(item, at: target)
        moving.insert("instances")
        listGeneration += 1
        do {
            let response = try await client.moveInstance(name, after: after)
            if let rev = response.rev?.counter, rev >= (orderRevisions["instances"] ?? 0), let ids = response.ids {
                orderRevisions["instances"] = rev
                instances = ids.compactMap { id in instances.first { $0.name == id } }
            }
            moving.remove("instances")
        } catch {
            moving.remove("instances")
            instances = previous
            if let error = APIError.from(error) { report(error) }
        }
        etag = nil
        await refresh()
    }

    /// The current chat's draft and not-sent messages move to the thread `cid`. The current chat's store lets go of
    /// the draft it held (its file is gone): the thread's store reads it from now on, and two stores never write one
    /// draft.
    @discardableResult
    private func adoptCurrent(_ name: String, into cid: String) -> Bool {
        let destination: ChatRef = cid == ChatRef.fromID ? .from : .thread(cid)
        let source = chats[ChatKey(instance: name, ref: .current)]
        let target = chats[ChatKey(instance: name, ref: destination)]
        let moved: Bool
        do {
            try source?.savePendingDraft()
            try target?.savePendingDraft()
            moved = try drafts.adoptCurrent(name, into: cid)
        } catch {
            report(.transport(code: (error as NSError).code,
                              message: "Could not move \(name)'s draft to its thread: \(error.localizedDescription)"))
            return false
        }
        if moved {
            source?.replaceSavedDraft(Draft())
            if let target { target.replaceSavedDraft((try? drafts.load(name, cid: cid)) ?? Draft()) }
        }
        return true
    }

    /// Main's data from before capability detection belongs to the legacy current chat.
    private func restoreLegacyCurrent(_ name: String) {
        outbox.restoreLegacyCurrent(name)
        do {
            let source = chats[ChatKey(instance: name, ref: .from)]
            let current = chats[ChatKey(instance: name, ref: .current)]
            try source?.savePendingDraft()
            try current?.savePendingDraft()
            let moved = try drafts.moveDraft(name, from: ChatRef.fromID, into: nil, draft: source?.draft)
            if moved {
                source?.replaceSavedDraft(Draft())
                if let current { current.replaceSavedDraft(try drafts.load(name)) }
            }
        } catch {
            report(.transport(code: (error as NSError).code,
                              message: "Could not move \(name)'s Main draft: \(error.localizedDescription)"))
        }
    }

    /// Mark `name`'s conversation `cid` (a thread's id, `"from"`, nil for the current chat) seen up to `version`, the
    /// feed version on screen (§7.5). False when the feed moved since (`409 stale_version`: send it again once the new
    /// version is shown) or the request failed.
    @discardableResult
    public func markSeen(_ name: String, version: String, cid: String? = nil) async -> Bool {
        do {
            let answer = try await client.seen(name, version: version, cid: cid)
            seenGeneration += 1
            if cachedBadge != nil {
                cachedBadge = nil
                etag = nil
            }
            reportBadge(answer.badge)
            var unread = answer.unread
            if let cid, case .loaded(var threads) = threadsState(name) {
                if cid == ChatRef.fromID {
                    threads.from.unread = false
                } else if let index = threads.threads.firstIndex(where: { $0.id == cid }) {
                    threads.threads[index].unread = false
                }
                threadStates[name] = .loaded(threads)
                // The row is unread while any other thread, or the From feed, is.
                unread = unread || threads.from.unread || threads.threads.contains(where: \.unread)
            }
            if let index = instances.firstIndex(where: { $0.name == name }) {
                instances[index].unread = unread
                if let threads = threads(name) {
                    instances[index].unreadMain = threads.from.unread
                    instances[index].unreadThreads = threads.threads.filter(\.unread).count
                }
            }
            return true
        } catch {
            guard let apiError = APIError.from(error) else { return false }
            if apiError.code != "stale_version" { report(apiError) }
            return false
        }
    }

    private func reportBadge(_ count: Int) {
        if badge != count { badge = count }
        badgeKnown = true
        onBadge?(count)
    }

    func report(_ error: APIError) {
        if self.error != error { self.error = error }
        if error.isUnpaired { onUnpaired?() }
    }
}

/// A conversation's place in the store's cache.
struct ChatKey: Hashable {
    let instance: String
    let ref: ChatRef
}

/// Lets the feed loop read, off the main actor, whether its chat is on screen (`watch`, §4).
final class WatchFlag: @unchecked Sendable {
    private let lock = NSLock()
    private var value = true

    var isOn: Bool {
        get { lock.withLock { value } }
        set { lock.withLock { value = newValue } }
    }
}

/// One chat: its feed, kept current by the long-poll; its draft; its not-sent messages; and its actions.
@MainActor
@Observable
public final class ChatStore {
    public enum Connection: Equatable, Sendable {
        case connecting
        case live
        /// The last request failed; the loop asks again at `retryAt`.
        case retrying(APIError, retryAt: Date)
        /// The loop stopped on a refusal (`unpaired`, `not_found`, …).
        case stopped(APIError)
        case idle
    }

    public let instance: String
    /// The conversation: the current chat, an open thread, the From feed, or an earlier chat (read-only).
    public let ref: ChatRef
    /// The feed on screen: always full (a partial answer is laid over it).
    public var feed: Feed? {
        guard !pendingReactions.isEmpty, var feed = polledFeed, let content = feed.content else { return polledFeed }
        for (index, item) in content.items.enumerated() {
            if let pending = pendingReactions[item.key], pending.chatID == content.chat?.id, item.reactionTarget != nil {
                var reactions = item.reactions.filter { $0.by != "operator" }
                // the operator's first, as the server lists them: the pills never swap when the answer lands
                if let operatorReaction = pending.operatorReaction { reactions.insert(operatorReaction, at: 0) }
                feed.content?.items[index].reactions = reactions
            }
        }
        return feed
    }

    private var polledFeed: Feed?
    /// The server has answered for the feed shown. One read from the disk is only looked at until then: nothing is
    /// marked seen, rated or answered on it. Sending does not wait for it: the outbox holds what cannot leave yet.
    public private(set) var confirmed = false
    @ObservationIgnored private var feedShowingAll = false
    @ObservationIgnored private var savedVersion: String?
    @ObservationIgnored private var saveTask: Task<Void, Never>?
    private var pendingReactions: [String: (chatID: String?, operatorReaction: Reaction?)] = [:]
    public private(set) var connection: Connection = .idle
    /// Every turn instead of the last 80 (§4.1): set by `showEarlier()`.
    public private(set) var showingAll = false
    /// What the composer holds; typing is saved after a short pause.
    public var draft: Draft {
        didSet {
            scheduleDraftSave(from: oldValue)
            if draft.attachments != oldValue.attachments {
                scanAddedPhotos(previous: oldValue.attachments)
            }
        }
    }
    /// The last action's answer, for the status line (`said`).
    public private(set) var said: String?
    /// The last action's failure (a refusal's message, or the network's).
    public private(set) var actionError: APIError?
    @ObservationIgnored private var attachError: String?
    /// A folder from the composer's Folder… is being shared or looked up: its mention is not in the draft yet.
    public private(set) var sharingFolders = false

    private enum PendingCard {
        case stateChange(PinnedCard)
        case artifact
    }

    private var pendingCards: [String: PendingCard] = [:]
    private var confirmedCards: [String: PinnedCard] = [:]

    @ObservationIgnored private weak var owner: InstancesStore?
    @ObservationIgnored private let draftFiles: DraftStore
    @ObservationIgnored private let watchFlag = WatchFlag()
    @ObservationIgnored private var pollTask: Task<Void, Never>?

    init(instance: String, ref: ChatRef = .current, owner: InstancesStore) {
        self.instance = instance
        self.ref = ref
        self.owner = owner
        draftFiles = owner.drafts
        draft = ref.isEarlier ? Draft() : (try? owner.drafts.load(instance, cid: ref.draftKey)) ?? Draft()
    }

    isolated deinit { flushDraft() }

    var client: APIClient? { owner?.client }

    /// An earlier chat: read-only, with no draft, no unsent messages, no seen marks.
    public var isEarlier: Bool { ref.isEarlier }

    /// The chat id actions name (§7): `"from"`, the thread's own, or the current chat's from the feed.
    public var chatID: String? { ref.seenID ?? feed?.content?.chat?.id }

    /// Messages of this conversation that are on their way or did not get there, oldest first. Only its own: another
    /// thread's never show here.
    public var unsent: [OutboxEntry] {
        guard !isEarlier else { return [] }
        return owner?.outbox.entries(for: instance, cid: ref.draftKey) ?? []
    }

    /// Structured answers stay on their cards while sending, and retain their body for Retry.
    public let questionAnswers = QuestionAnswers()
    /// Talk is open in this chat: what an answered card starts is heard.
    public var talking = false

    @ObservationIgnored private var mailCheckDue: [String: ContinuousClock.Instant] = [:]
    @ObservationIgnored private var checkingMail: Set<String> = []
    public private(set) var mailCheckErrors: [String: APIError] = [:]

    public func refreshMailDraft(file: String) async {
        let now = ContinuousClock.now
        guard confirmed, let client, !checkingMail.contains(file),
              mailCheckDue[file].map({ $0 <= now }) ?? true else { return }
        mailCheckDue[file] = now.advanced(by: .seconds(20))
        checkingMail.insert(file)
        defer { checkingMail.remove(file) }
        do {
            let draft = try await client.refreshMailDraft(instance, file: file)
            mailCheckErrors.removeValue(forKey: file)
            let current = content?.items.compactMap { item -> MailDraft? in
                guard case .sent(let message) = item, message.file == file else { return nil }
                return message.mailDraft
            }.first
            if draft != current, isPolling {
                stop()
                start()
            }
        } catch {
            if let error = APIError.from(error) { mailCheckErrors[file] = error }
        }
    }

    public func answerQuestion(file: String, picked: [Int], other: String?,
                               text: String? = nil, mail: MailEdit? = nil, isDraft: Bool = false) async {
        guard confirmed, let client, let chatID else { return }
        await questionAnswers.send(file: file, cid: chatID, picked: picked, other: other,
                                   text: text, mail: mail, isDraft: isDraft, voice: talking, instance: instance,
                                   client: client)
        if questionAnswers.pending[file]?.error?.code == "changed", isPolling {
            stop()
            start()
        }
    }

    public func retryQuestion(file: String) async {
        guard let client else { return }
        await questionAnswers.retry(file: file, instance: instance, client: client)
    }

    public func recordMarkedAnswer(file: String, mid: String, response: SendResponse) {
        questionAnswers.recordAnswer(file: file, cid: chatID ?? ref.draftKey ?? "", mid: mid,
                                     said: response.said, answer: response.answer)
    }

    public var content: FeedContent? { feed?.content }

    public var activeCards: [PinnedCard] { cards.filter { $0.state == "active" } }

    public var closedCards: [PinnedCard] {
        let closed = cards.filter { $0.state == "closed" }.sorted {
            ($0.closedAt ?? $0.updated) > ($1.closedAt ?? $1.updated)
        }
        return Array(closed.prefix(10))
    }

    private var cards: [PinnedCard] {
        var cards = content?.cards ?? []
        for confirmed in confirmedCards.values {
            if let index = cards.firstIndex(where: { $0.id == confirmed.id }) {
                cards[index] = confirmed
            } else {
                cards.append(confirmed)
            }
        }
        for case .stateChange(let pending) in pendingCards.values {
            if let index = cards.firstIndex(where: { $0.id == pending.id }) {
                cards[index].state = pending.state
                cards[index].closedBy = pending.closedBy
                cards[index].closedAt = pending.closedAt
            } else {
                cards.append(pending)
            }
        }
        return cards
    }

    /// Whether the chat is on screen now (`watch`, §4): false while a sheet covers it. Read at each request; use
    /// `setWatching` to have the change reach the server at once.
    public var watching: Bool {
        get { watchFlag.isOn }
        set { watchFlag.isOn = newValue }
    }

    /// A sheet covers the chat (false) or left it (true). A held long-poll keeps marking the device as watching until
    /// it answers, so the loop starts again now with the new `watch` (§4): the server stops skipping this device's
    /// pushes for the chat at once, as the web's covering sheet does.
    public func setWatching(_ on: Bool) {
        guard watchFlag.isOn != on else { return }
        watchFlag.isOn = on
        if pollTask != nil {
            stop()
            start()
        }
    }

    /// The long-poll is running (the chat is on screen and the app in front).
    public var isPolling: Bool { pollTask != nil }

    // MARK: The feed loop

    /// Start the long-poll (§4). Call when the chat comes on screen; `stop()` when it leaves.
    public func start() {
        guard pollTask == nil, let client else { return }
        connection = .connecting
        let flag = watchFlag
        owner?.beginFeed(instance, ref: ref)
        let all = showingAll
        let name = instance
        let ref = ref
        let path = APIClient.feedPath(name, ref)
        pollTask = Task { [weak self] in
            await self?.restoreFeed(client, path: path, all: all)
            guard !Task.isCancelled, let poll = self?.makePoll(client, all: all, flag: flag) else { return }
            do {
                for try await event in poll {
                    guard !Task.isCancelled, let self else { return }
                    self.apply(event)
                }
            } catch {
                guard let error = APIError.from(error) else { return }
                if !Task.isCancelled {
                    if error.status == 401 || error.status == 404 {
                        self?.saveTask?.cancel()
                        await self?.saveTask?.value
                        await client.cache?.remove(path)
                        self?.savedVersion = nil
                    }
                    if !Task.isCancelled { self?.halt(error) }
                }
            }
        }
    }

    private func restoreFeed(_ client: APIClient, path: String, all: Bool) async {
        guard polledFeed == nil, !all,
              let cached = await client.cachedValue(path, as: Feed.self),
              !Task.isCancelled else { return }
        applyCachedFeed(cached.value)
    }

    func applyCachedFeed(_ feed: Feed) {
        guard polledFeed == nil, !showingAll, !feed.partial, feed.content != nil,
              feed.reply == nil, feed.live.isEmpty else { return }
        polledFeed = feed
        feedShowingAll = false
        savedVersion = feed.version
        confirmed = false
    }

    private func makePoll(_ client: APIClient, all: Bool, flag: WatchFlag) -> FeedPoll {
        FeedPoll(client: client, instance: instance, ref: ref, all: all,
                 held: feedShowingAll == all ? polledFeed : nil, watching: { flag.isOn })
    }

    public func stop() {
        flushDraft()
        if pollTask != nil {
            owner?.endFeed(instance, ref: ref)
            if let client { UXLog.shared.stoppedFollowing(instance, server: client.credential.baseURL) }
        }
        pollTask?.cancel()
        pollTask = nil
        if case .stopped = connection { return }
        connection = .idle
    }

    /// "Show the N earlier messages": every turn from now on (§4.1).
    public func showEarlier() {
        guard !showingAll else { return }
        showingAll = true
        if pollTask != nil {
            stop()
            start()
        }
    }

    func apply(_ event: FeedEvent) {
        switch event {
        case .feed(let feed):
            let moved = polledFeed != nil && polledFeed?.version != feed.version
            polledFeed = feed
            confirmed = true
            if let content = feed.content { MailPreviewCache.shared.access(instance, content.mailAccess) }
            if !isEarlier, let client { UXLog.shared.observeReply(feed, server: client.credential.baseURL) }
            if !questionAnswers.edits.isEmpty || !questionAnswers.mailEdits.isEmpty || !questionAnswers.pending.isEmpty {
                for case .sent(let message) in feed.content?.items ?? [] {
                    guard let file = message.file else { continue }
                    if let request = message.fileRequest, request.state != "pending" {
                        // The feed says it all from here: cancelling a queued return opens the card again.
                        questionAnswers.forget(file: file)
                    } else if let answer = message.answer {
                        questionAnswers.receiveAnswer(file: file, answer: answer)
                    } else if let draft = message.mailDraft {
                        questionAnswers.reconcileMail(file: file, draft: draft)
                    }
                }
            }
            feedShowingAll = showingAll
            saveFeed(feed)
            // The poll can deliver a snapshot taken before the POST completed.
            if let cards = feed.content?.cards, !confirmedCards.isEmpty {
                confirmedCards = confirmedCards.filter { id, confirmed in
                    cards.contains { $0.id == id && $0.rev < confirmed.rev }
                }
            }
            connection = .live
            if let mids = feed.content?.mids, !isEarlier {
                owner?.outbox.reconcile(instance: instance, mids: mids)
            }
            // A turn, a title from the first message, a reply starting or ending: the thread list says so too.
            if moved, !isEarlier { owner?.threadsMoved(instance) }
        case .failed(let error, let delay):
            connection = .retrying(error, retryAt: Date().addingTimeInterval(delay.seconds))
        }
    }

    private func saveFeed(_ feed: Feed) {
        guard !showingAll, !feed.partial, feed.content != nil, feed.reply == nil, feed.live.isEmpty,
              savedVersion != feed.version, let cache = client?.cache else { return }
        savedVersion = feed.version
        let path = APIClient.feedPath(instance, ref)
        let stamp = owner?.feedStamp(instance, ref: ref, feed: feed)
        saveTask?.cancel()
        saveTask = Task {
            guard let data = await InstancesStore.encodeFeed(feed), !Task.isCancelled else { return }
            await cache.store(data, etag: nil, feedStamp: stamp, for: path)
        }
    }

    func halt(_ error: APIError) {
        if pollTask != nil { owner?.endFeed(instance, ref: ref) }
        pollTask = nil
        connection = .stopped(error)
        owner?.report(error)
    }

    // MARK: Sending

    /// Send what the composer holds (text, ↩ Reply cards, files) in `mode`. The outbox takes it first, so the draft
    /// clears at once and a failed send stays in the chat as not sent. Successful sends leave no toast because
    /// the message's row in the timeline already shows it was sent.
    @discardableResult
    public func send(mode: SendMode = .now) async -> Result<SendResponse, APIError> {
        await send(mode: mode, looking: nil)
    }

    @discardableResult
    public func send(mode: SendMode, looking: DeckLooking?) async -> Result<SendResponse, APIError> {
        guard let owner, !isEarlier, canWrite else { return .failure(.notPaired) }
        flushDraft()
        var message = OutgoingMessage(text: draft.text, mode: mode, quotes: draft.quotes,
                                      files: owner.drafts.outgoingFiles(draft, for: instance, cid: ref.draftKey),
                                      cid: ref.draftKey)
        message.looking = looking
        if let client { UXLog.shared.beginSend(message, instance: instance, server: client.credential.baseURL) }
        do {
            try owner.outbox.enqueue(message, to: instance)
        } catch {
            return finish(.failure(error))
        }
        draft = Draft()
        let result = finish(await owner.outbox.deliver(message.mid), inRow: true)
        if case .success = result { owner.threadsMoved(instance) }
        return result
    }

    /// The photo on its way to a request, or not sent: kept in Main when the request's own chat has ended.
    public func photoAnswer(to file: String) -> OutboxEntry? {
        owner?.outbox.entries.first { $0.instance == instance && $0.replyTarget == file }
    }

    /// An ended chat's request can still be answered: the server puts the photo in Main.
    public func canAnswerPhotoRequest(_ file: String) -> Bool {
        guard confirmed, owner?.draftWritesAllowed == true,
              content?.items.contains(where: { TalkPhotoRequest(answerable: $0)?.file == file }) == true,
              photoAnswer(to: file) == nil else { return false }
        let pending = questionAnswers.pending[file]
        return pending?.sending != true && pending?.answer == nil && pending?.said == nil
            && pending?.error?.code != "closed"
    }

    public func sendRequestedPhoto(_ data: Data, name: String, mimeType: String, to file: String) async {
        // The request may have closed while the photo was taken: it still goes, and arrives as an ordinary message.
        guard let owner, owner.draftWritesAllowed, photoAnswer(to: file) == nil else { return }
        attachStarted()
        let url = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: url) }
        var message = OutgoingMessage(text: "", mode: feed?.reply == nil ? .now : .queue,
                                      files: [OutgoingFile(name: name, mimeType: mimeType, fileURL: url)],
                                      cid: isEarlier ? ChatRef.fromID : ref.draftKey)
        message.replyTarget = file
        do {
            try data.write(to: url, options: .atomic)
            try owner.outbox.enqueue(message, to: instance)
        } catch {
            attachFailed(error.localizedDescription)
            return
        }
        if let client { UXLog.shared.beginSend(message, instance: instance, server: client.credential.baseURL) }
        let result = finish(await owner.outbox.deliver(message.mid), inRow: true)
        if case .success(let response) = result {
            if response.answer != nil { recordMarkedAnswer(file: file, mid: message.mid, response: response) }
            owner.threadsMoved(instance)
        }
    }

    /// Retry a failed reply (§4.4 `failure.retry`): its text, with `retry_of` when the server gave one.
    @discardableResult
    public func retryReply(_ retry: FailureRetry) async -> Result<SendResponse, APIError> {
        guard let owner, canWrite else { return .failure(.notPaired) }
        guard confirmed else {
            return .failure(.transport(code: 0, message: "Wait for the chat to connect before retrying."))
        }
        let message = OutgoingMessage(text: retry.text, mode: .now, retryOf: retry.retryOf, cid: ref.draftKey)
        if let client { UXLog.shared.beginSend(message, instance: instance, server: client.credential.baseURL) }
        return finish(await owner.outbox.send(message, to: instance), inRow: true)
    }

    /// Send a not-sent message again with its `mid`.
    @discardableResult
    public func retry(_ mid: String) async -> Result<SendResponse, APIError>? {
        let target = owner?.outbox.entries.first(where: { $0.mid == mid })?.replyTarget
        guard canWrite || target != nil && owner?.draftWritesAllowed == true else { return nil }
        guard let result = await owner?.outbox.retry(mid) else { return nil }
        if let target, case .success(let response) = result {
            if response.answer != nil { recordMarkedAnswer(file: target, mid: mid, response: response) }
            owner?.threadsMoved(instance)
        }
        return finish(result, inRow: true)
    }

    /// Put a not-sent message back in the composer to change it: it leaves the outbox, and sending it again makes a
    /// new message (a new `mid`, PLAN §2.3). Its files come back as the draft's.
    public func editUnsent(_ mid: String) {
        guard canWrite, let owner, let entry = owner.outbox.entries.first(where: { $0.mid == mid && $0.state == .notSent })
        else { return }
        guard entry.replyTarget == nil else { return }
        var restored = draft
        restored.text = [restored.text, entry.text].filter { !$0.isEmpty }.joined(separator: "\n\n")
        restored.quotes += entry.quotes
        for file in entry.files {
            if let copy = try? owner.drafts.attach(owner.outbox.fileURL(of: file, in: entry), name: file.name,
                                                   for: instance, cid: ref.draftKey) {
                restored.attachments.append(copy)
            }
        }
        do {
            try draftFiles.save(restored, for: instance, cid: ref.draftKey)
            replaceSavedDraft(restored)
            owner.outbox.discard(mid)
        } catch {
            reportDraftSaveError(error)
        }
    }

    /// Drop a not-sent message.
    public func discardUnsent(_ mid: String) {
        owner?.outbox.discard(mid)
    }

    // MARK: The composer's draft

    /// Copy a file into the draft (Files, a drop). Its copy is the app's, so the picker's loan can end.
    @discardableResult
    public func attach(fileAt url: URL, name: String? = nil) -> Bool {
        guard let owner, canWrite else { return false }
        do {
            let file = try owner.drafts.attach(url, name: name, for: instance, cid: ref.draftKey)
            draft.attachments.append(file)
            return true
        } catch {
            actionError = .transport(code: (error as NSError).code,
                                     message: "Could not attach \(name ?? url.lastPathComponent): \(error.localizedDescription)")
            return false
        }
    }

    /// Attach bytes (a photo, a pasted image) as `name`.
    @discardableResult
    public func attach(data: Data, name: String) -> Bool {
        guard let owner, canWrite else { return false }
        do {
            draft.attachments.append(try owner.drafts.attach(data: data, name: name, for: instance, cid: ref.draftKey))
            return true
        } catch {
            actionError = .transport(code: (error as NSError).code,
                                     message: "Could not attach \(name): \(error.localizedDescription)")
            return false
        }
    }

    private func scanAddedPhotos(previous: [DraftAttachment]) {
        let known = Set(previous.map(\.id))
        for attachment in draft.attachments where attachment.photoCodes == nil
            && attachment.mimeType.hasPrefix("image/") && !known.contains(attachment.id) {
            let url = draftFiles.fileURL(of: attachment, for: instance, cid: ref.draftKey)
            Task { [weak self] in
                let codes = await PhotoCodes.readFile(url)
                guard let self, let index = draft.attachments.firstIndex(where: { $0.id == attachment.id }) else { return }
                draft.attachments[index].photoCodes = codes
            }
        }
    }

    /// What was dropped or pasted could not be read as a file: said where a failed attachment is, until the next one is
    /// added (`attachStarted`) or it is dismissed.
    public func attachFailed(_ message: String) {
        attachError = message
        actionError = .transport(code: 0, message: message)
    }

    /// Something else is being attached: what was said of the last try is over. Any other error stays.
    public func attachStarted() {
        if let attachError, actionError?.message == attachError { actionError = nil }
        attachError = nil
    }

    public func removeAttachment(_ id: String) {
        draft.attachments.removeAll { $0.id == id }
    }

    /// Folder… in the composer's + menu: let the instance read each of `paths` (folders on the server Mac) from its next
    /// run — the reply to this message is one — as Settings → Access → Shared folders does, and name each in the draft
    /// as `shared/<label>/`. New shares are read-only and existing shares keep their mode. The composer does not
    /// send while `sharingFolders`, so the message never leaves without the folders it names. False with `actionError`
    /// set when a grant fails or the server does not share folders.
    @discardableResult
    public func shareFolders(_ paths: [String]) async -> Bool {
        guard let client, canWrite, !paths.isEmpty, !sharingFolders else { return false }
        sharingFolders = true
        defer { sharingFolders = false }
        do {
            for path in paths {
                let answer = try await client.grantAccess(instance, .folder(path))
                guard let folders = answer.folders else {
                    actionError = .transport(code: 0, message: "This server cannot share folders: update it first.")
                    return false
                }
                guard let label = answer.granted?.label ?? SharedFolderReference.label(for: path, in: folders) else {
                    actionError = .transport(code: 0, message: "Shared \(path), but could not tell its name under "
                                             + "shared/: see Settings → Access.")
                    return false
                }
                draft.text = SharedFolderReference.appending(label, to: draft.text)
            }
            actionError = nil
            return true
        } catch {
            guard let error = APIError.from(error) else { return false }
            actionError = error
            owner?.report(error)
            return false
        }
    }

    /// A folder already shared, picked in Folder…'s list: named in the draft only while it is still shared (read again
    /// now: another device may have stopped sharing it since the list was read). Never grants anything.
    @discardableResult
    public func mentionSharedFolder(_ folder: AccessResponse.SharedFolder) async -> Bool {
        guard let client, canWrite, !sharingFolders else { return false }
        sharingFolders = true
        defer { sharingFolders = false }
        do {
            let folders = try await client.access(instance).folders
            guard folders?.contains(where: { $0.label == folder.label && $0.path == folder.path }) == true else {
                actionError = .transport(code: 0, message: "shared/\(folder.label)/ is no longer shared with "
                                         + "\(instance).")
                return false
            }
            draft.text = SharedFolderReference.appending(folder.label, to: draft.text)
            actionError = nil
            return true
        } catch {
            guard let error = APIError.from(error) else { return false }
            actionError = error
            owner?.report(error)
            return false
        }
    }

    /// The folders this instance reads now (Settings → Access → Shared folders); nil when the server has none to tell.
    public func sharedFolders() async throws -> [AccessResponse.SharedFolder]? {
        guard let client else { throw APIError.notPaired }
        return try await client.access(instance).folders
    }

    /// Where a draft attachment's copy is, for a preview.
    public func fileURL(of attachment: DraftAttachment) -> URL? {
        owner?.drafts.fileURL(of: attachment, for: instance, cid: ref.draftKey)
    }

    /// A ↩ Reply card: `quote` with an empty answer (`doc`: the document it came from). Returns its index.
    @discardableResult
    public func addQuote(_ quote: String, doc: String = "") -> Int {
        addQuote(quote, doc: doc, card: nil)
    }

    @discardableResult
    public func addQuote(_ quote: String, doc: String = "", card: String?) -> Int {
        var entry = Quote(quote: quote, doc: doc)
        entry.card = card
        draft.quotes.append(entry)
        return draft.quotes.count - 1
    }

    public func removeQuote(at index: Int) {
        guard draft.quotes.indices.contains(index) else { return }
        draft.quotes.remove(at: index)
    }

    // Screen observations never invalidate the feed's views.
    @ObservationIgnored private var shownReceipts: Set<ReceiptTarget> = []
    private var markedRead: Set<ReceiptTarget> = []

    private func receiptCID(_ feedCID: String?) -> String? {
        // Use Main's concrete conversation ID when known, including when it is opened from the archive.
        feedCID ?? ref.cid ?? ref.seenID
    }

    private func receiptTarget(_ item: FeedItem) -> ReceiptTarget? {
        item.receiptTarget(cid: receiptCID(polledFeed?.content?.chat?.id))
    }

    public func isRead(_ item: FeedItem) -> Bool {
        if item.readReceipt != nil { return true }
        guard let target = receiptTarget(item) else { return false }
        return markedRead.contains(target) || owner?.receipts?.events.contains {
            $0.instance == instance && $0.target == target && $0.state == .read
        } == true
    }

    public func readTarget(for item: FeedItem) -> ReceiptTarget? {
        guard owner?.receipts != nil else { return nil }
        return receiptTarget(item)
    }

    public func markRead(_ target: ReceiptTarget) {
        guard let owner, let queue = owner.receipts, markedRead.insert(target).inserted else { return }
        queue.enqueue(ReceiptEvent(instance: instance, target: target, state: .read))
        owner.retryReceipts()
    }

    public func reportShown(_ items: [FeedItem], feedCID: String?) {
        guard polledFeed?.content?.chat?.id == feedCID, let owner, let queue = owner.receipts else { return }
        let cid = receiptCID(feedCID)
        let at = Date()
        let events = items.compactMap { item -> ReceiptEvent? in
            guard let target = item.receiptTarget(cid: cid), shownReceipts.insert(target).inserted else { return nil }
            return ReceiptEvent(instance: instance, target: target, state: .shown, at: at)
        }
        if queue.enqueue(events) { owner.retryReceipts() }
    }

    public func canReact(to item: FeedItem) -> Bool {
        guard confirmed, !isEarlier, let content = polledFeed?.content, !content.archived,
              let target = item.reactionTarget else { return false }
        // an answer with no text (a failure) cannot hold a reaction: the server refuses it
        if case .assistant(let answer) = item, answer.content.isEmpty { return false }
        return target.file != nil || content.chat?.id != nil
    }

    public func react(_ item: FeedItem, emoji: String) async {
        guard let client, pendingReactions[item.key] == nil,
              let current = polledFeed?.content?.items.first(where: { $0.key == item.key }),
              canReact(to: current), let target = current.reactionTarget else { return }
        let chatID = polledFeed?.content?.chat?.id
        let updated = Reaction.applying(operatorEmoji: emoji, to: current.reactions)
        let operatorReaction = updated.first(where: { $0.by == "operator" })
        pendingReactions[item.key] = (chatID, operatorReaction)
        defer { pendingReactions[item.key] = nil }
        do {
            let reactions = try await client.react(instance: instance, cid: target.k == nil ? nil : chatID,
                                                   k: target.k, file: target.file, emoji: operatorReaction?.emoji ?? "")
            if polledFeed?.content?.chat?.id == chatID,
               let index = polledFeed?.content?.items.firstIndex(where: { $0.key == item.key }) {
                polledFeed?.content?.items[index].reactions = reactions
            }
            actionError = nil
            // A poll that started before the POST may still hold the old reactions.
            if isPolling {
                stop()
                start()
            }
        } catch {
            guard let error = APIError.from(error) else { return }
            actionError = error
            owner?.report(error)
        }
    }

    // MARK: Feedback (§9)

    /// Thumbs on an answer (`k` in this chat) or a message the instance sent (`file`). Returns the rating's id.
    @discardableResult
    public func rate(k: Int? = nil, file: String? = nil, thumb: String, reason: String? = nil,
                     about: String? = nil) async -> String? {
        let body: FeedbackRequest
        if let file {
            body = .rateMessage(file: file, thumb: thumb, reason: reason, about: about)
        } else if let k, let cid = ref.cid ?? feed?.content?.chat?.id {
            body = .rateChat(cid: cid, k: k, thumb: thumb, reason: reason, about: about)
        } else {
            return nil
        }
        return await feedback(body)
    }

    /// Remove a rating.
    public func clearRating(_ id: String) async {
        await feedback(FeedbackRequest(op: "clear", id: id))
    }

    /// Deliver a rating (`reason`: an updated one makes a replacement first). Returns the current rating's id.
    @discardableResult
    public func sendRating(_ id: String, reason: String? = nil) async -> String? {
        await feedback(FeedbackRequest(op: "send", reason: reason, id: id))
    }

    /// Keep a rating but take it off the next message.
    public func unpend(_ id: String) async {
        await feedback(FeedbackRequest(op: "unpend", id: id))
    }

    @discardableResult
    private func feedback(_ body: FeedbackRequest) async -> String? {
        guard let client else { return nil }
        do {
            let answer = try await client.feedback(instance, body)
            said = answer.said
            actionError = nil
            return answer.id
        } catch {
            guard let error = APIError.from(error) else { return nil }
            actionError = error
            owner?.report(error)
            return nil
        }
    }

    /// Clear the last action's answer and failure once shown.
    public func dismissStatus() {
        said = nil
        actionError = nil
    }

    // MARK: Actions (§7)

    public func closeCard(_ id: String) async {
        await setCardClosed(id, closed: true)
    }

    public func reopenCard(_ id: String) async {
        await setCardClosed(id, closed: false)
    }

    private func setCardClosed(_ id: String, closed: Bool) async {
        _ = await updateCard(id, closed: closed) { client, cid in
            try await client.setCardClosed(instance, cid: cid, id: id, closed: closed)
        }
    }

    public func makeCardArtifact(_ id: String) async -> PinnedCard? {
        await updateCard(id) { client, cid in
            try await client.makeCardArtifact(instance, cid: cid, id: id)
        }
    }

    private func updateCard(_ id: String, closed: Bool? = nil,
                            request: (APIClient, String) async throws -> PinnedCard) async -> PinnedCard? {
        let state = closed == false ? "closed" : "active"
        guard !isEarlier, let client, let chatID, pendingCards[id] == nil,
              var card = cards.first(where: { $0.id == id && $0.state == state }) else { return nil }
        if let closed {
            card.state = closed ? "closed" : "active"
            card.closedBy = closed ? "operator" : nil
            card.closedAt = closed ? Date() : nil
            pendingCards[id] = .stateChange(card)
        } else {
            pendingCards[id] = .artifact
        }
        defer { pendingCards[id] = nil }
        do {
            let confirmed = try await request(client, chatID)
            let feedRevision = content?.cards.first { $0.id == id }?.rev
            let feedHasChange = feedRevision.map { $0 >= confirmed.rev } ?? false
            confirmedCards[id] = feedHasChange ? nil : confirmed
            said = nil
            actionError = nil
            reconnectIfWaiting()
            return confirmed
        } catch {
            guard let error = APIError.from(error) else { return nil }
            actionError = error
            owner?.report(error)
            return nil
        }
    }

    public func unqueue(_ mid: String) async {
        let name = instance
        let cid = ref.seenID
        if await act({ try await $0.unqueue(name, mid: mid, cid: cid) }) { questionAnswers.forget(mid: mid) }
    }

    public func requeue(_ mid: String, _ text: String) async -> Bool {
        let name = instance
        let cid = ref.seenID
        return await act { try await $0.requeue(name, mid: mid, text: text, cid: cid) }
    }

    public func uncycle(_ item: LaterItem) async {
        let name = instance
        await act { try await $0.uncycle(name, mid: item.mid, file: item.file) }
    }

    public func recycle(_ item: LaterItem, _ text: String) async -> Bool {
        let name = instance
        return await act { try await $0.recycle(name, mid: item.mid, file: item.file, text: text) }
    }

    public func stopReply() async {
        guard let cid = chatID else { return }
        let name = instance
        await act { try await $0.stop(name, cid: cid) }
    }

    /// End this conversation (§7.3): on a server with threads, this thread only. False when it was not ended.
    @discardableResult
    public func end() async -> Bool {
        guard let cid = chatID else { return false }
        let name = instance
        let thread = threadID
        if let thread { owner?.beginEnding(name, thread) }
        let ended = await act { try await $0.end(name, cid: cid) }
        if let thread { owner?.finishEnding(name, thread, ended: ended) }
        owner?.threadsMoved(instance)
        return ended
    }

    /// This conversation's thread id, when it is an open thread: the one whose sidebar row an end hides at once.
    private var threadID: String? {
        if case .thread(let id) = ref { return id }
        return nil
    }

    /// Close this thread unasked because it looked empty. False when the server found something in it since
    /// (`409 not_empty`): nothing was ended, and the caller asks first. Any other failure reports as `end` does.
    public func endIfEmpty() async -> Bool {
        guard let cid = chatID, let client else { return true }
        let name = instance
        let thread = threadID
        if let thread { owner?.beginEnding(name, thread) }
        do {
            said = try await client.end(name, cid: cid, ifEmpty: true).said
            actionError = nil
            if let thread { owner?.finishEnding(name, thread, ended: true) }
        } catch {
            if let thread { owner?.finishEnding(name, thread, ended: false) }
            guard let error = APIError.from(error) else { return true }
            if error.code == "not_empty" {
                owner?.threadsMoved(instance)
                return false
            }
            actionError = error
            owner?.report(error)
        }
        owner?.threadsMoved(instance)
        return true
    }

    /// Clear this conversation (§7.4). Main or an open thread starts fresh in place and keeps its earlier messages.
    /// A server before threads ends the open chat and starts another.
    public func clear() async {
        guard let cid = chatID else { return }
        let name = instance
        guard await act({ try await $0.clear(name, cid: cid) }) else { return }
        showingAll = false
        if isPolling {
            stop()
            start()
        }
    }

    /// Rename this thread (§7.8). False when refused (a blank title, an ended thread): `actionError` says why.
    @discardableResult
    public func rename(_ title: String) async -> Bool {
        guard case .thread(let cid) = ref, let owner else { return false }
        let name = instance
        guard await act({ try await $0.rename(name, cid: cid, title: title) }) else { return false }
        await owner.refreshThreads(instance)
        return true
    }

    @discardableResult
    public func setModel(_ model: String, effort: String, once: Bool) async -> Bool {
        let name = instance
        let cid = chatID ?? ""
        guard await act({ try await $0.setChatModel(name, cid: cid, model: model, effort: effort, once: once) }) else {
            return false
        }
        if isPolling {
            stop()
            start()
        }
        return true
    }

    @discardableResult
    public func reopen() async -> Bool {
        guard let cid = chatID ?? ref.cid, let owner else { return false }
        let name = instance
        guard await act({ try await $0.reopen(name, cid: cid) }) else { return false }
        if isPolling {              // a look begun before it would show the archived page again
            stop()
            start()
        }
        await owner.finishReopening(name, cid)
        return true
    }

    /// The thread's title: the list's (current after a rename), else the feed's, else nil (a server before threads).
    public var title: String? {
        if case .thread(let cid) = ref, let row = owner?.threads(instance)?.threads.first(where: { $0.id == cid }) {
            return row.title
        }
        return feed?.content?.chat?.title
    }

    /// The feed's end is on screen in a window that shows the chat: mark the version shown seen (§7.5).
    @discardableResult
    public func markSeen() async -> Bool {
        guard confirmed, !isEarlier, let version = feed?.version, let owner else { return false }
        return await owner.markSeen(instance, version: version, cid: ref.seenID)
    }

    /// Retry seen with the current feed version, backing off until it succeeds or the caller cancels.
    public func markSeenUntilDone() async -> Bool {
        var delay = 2
        while !Task.isCancelled {
            guard confirmed, !isEarlier, feed != nil, let sleep = owner?.sleep else { return false }
            if await markSeen() { return !Task.isCancelled }
            guard !Task.isCancelled, feed != nil, owner != nil else { return false }
            do { try await sleep(.seconds(delay)) } catch { return false }
            delay = min(delay * 2, 30)
        }
        return false
    }

    /// The chat left the screen (§7.6): pushes for it reach this device again at once.
    public func away() async {
        guard !isEarlier, let client else { return }
        _ = try? await client.away(instance, cid: ref.seenID)
    }

    @discardableResult
    private func act(_ action: @escaping @Sendable (APIClient) async throws -> SaidResponse) async -> Bool {
        guard let client else { return false }
        do {
            said = try await action(client).said
            actionError = nil
            reconnectIfWaiting()
            return true
        } catch {
            guard let error = APIError.from(error) else { return false }
            actionError = error
            owner?.report(error)
            return false
        }
    }

    /// The server answered an action while the feed loop waits out a backoff: ask for the feed now rather than
    /// show "offline" over a chat that is reachable.
    public func reconnectIfWaiting() {
        guard pollTask != nil, case .retrying = connection else { return }
        stop()
        start()
    }

    /// Successful sends and retries clear the toast because the message's row in the timeline already shows it was sent.
    /// `inRow`: the message stayed in the chat as not sent, and its row says why: a status line would say it again.
    private func finish(_ result: Result<SendResponse, APIError>, inRow: Bool = false) -> Result<SendResponse, APIError> {
        switch result {
        case .success:
            said = nil
            actionError = nil
            reconnectIfWaiting()
        case .failure(let error):
            actionError = inRow ? nil : error
            if error.isUnpaired { owner?.report(error) }
        }
        return result
    }

    public func prepareTyped(_ event: TypedPreparation.Event, speaking: Bool) {
        guard let client, TypedPreparation.shared.shouldAsk(event, server: client.credential.baseURL,
            instance: instance, ref: ref, writable: canWrite && content?.archived != true,
            replying: feed?.reply != nil, speaking: speaking) else { return }
        Task { [instance, ref] in await client.prepareTyped(instance, cid: ref.seenID) }
    }

    private var canWrite: Bool {
        guard owner?.draftWritesAllowed == true else { return false }
        switch ref {
        case .earlier: return false
        case .current: return owner?.threadsState(instance) == .unsupported
        case .thread, .from: return owner?.threadsState(instance) != .unsupported
        }
    }

    @ObservationIgnored private var replacingSavedDraft = false
    @ObservationIgnored private var draftSaveTask: Task<Void, Never>?
    @ObservationIgnored private var pendingDraft: (value: Draft, firstEdit: ContinuousClock.Instant)?

    func appendVoiceDraft(_ text: String) throws {
        guard owner?.draftWritesAllowed == true else { throw APIError.notPaired }
        try savePendingDraft()
        var updated = draft
        updated.text = [updated.text, text].filter { !$0.isEmpty }.joined(separator: "\n\n")
        try draftFiles.save(updated, for: instance, cid: ref.draftKey)
        replaceSavedDraft(updated)
    }

    func replaceSavedDraft(_ value: Draft) {
        draftSaveTask?.cancel()
        draftSaveTask = nil
        pendingDraft = nil
        replacingSavedDraft = true
        draft = value
        replacingSavedDraft = false
    }

    static func draftSaveDeadline(firstEdit: ContinuousClock.Instant, lastEdit: ContinuousClock.Instant)
        -> ContinuousClock.Instant {
        min(lastEdit + .milliseconds(500), firstEdit + .seconds(2))
    }

    private func scheduleDraftSave(from previous: Draft) {
        guard !replacingSavedDraft, canWrite, draft != previous else { return }
        let now = ContinuousClock.now
        let first = pendingDraft?.firstEdit ?? now
        let deadline = Self.draftSaveDeadline(firstEdit: first, lastEdit: now)
        pendingDraft = (draft, first)
        if deadline <= now || draft.text.isEmpty || draft.quotes != previous.quotes || draft.attachments != previous.attachments {
            flushDraft()
            return
        }
        draftSaveTask?.cancel()
        draftSaveTask = Task { [weak self] in
            do { try await Task.sleep(until: deadline, clock: .continuous) } catch { return }
            guard !Task.isCancelled else { return }
            self?.flushDraft()
        }
    }

    func savePendingDraft() throws {
        draftSaveTask?.cancel()
        draftSaveTask = nil
        guard let pendingDraft else { return }
        do {
            try draftFiles.save(pendingDraft.value, for: instance, cid: ref.draftKey)
        } catch {
            reportDraftSaveError(error)
            throw error
        }
        self.pendingDraft = nil
    }

    public func flushDraft() {
        try? savePendingDraft()
    }

    func retireDraft() {
        flushDraft()
        pendingDraft = nil
    }

    private func reportDraftSaveError(_ error: any Error) {
        actionError = .transport(code: (error as NSError).code,
                                 message: "Could not keep the draft: \(error.localizedDescription)")
    }
}

extension Duration {
    var seconds: TimeInterval {
        let (seconds, attoseconds) = components
        return TimeInterval(seconds) + TimeInterval(attoseconds) / 1e18
    }
}
