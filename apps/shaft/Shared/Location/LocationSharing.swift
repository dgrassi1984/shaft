import CoreLocation
import MapKit
import Observation
import OSLog
import SHAFTKit
#if os(iOS)
import UIKit
#else
import AppKit
#endif

/// This device's share of the operator's location (Settings › Location, on the iPhone and the Mac): the opt-in, the
/// system's location permission it asks for, the significant-change monitoring (and, on the iPhone, visits) and the
/// queue of reports to the server. Turning it on asks for the permission when the system has not been asked yet; a
/// refusal is shown with a way to the system's settings (`permissionDenied`, `settingsURL`).
/// On the iPhone it also watches the nearest places with waiting reminders. An entry or monitored exit reports the
/// circle's centre and radius immediately. In the background iOS gives a region event seconds to run.
@MainActor
@Observable
final class LocationSharing: NSObject, @preconcurrency CLLocationManagerDelegate {
    private struct PendingReport: Codable {
        let id: UUID
        let report: LocationReport

        init(report: LocationReport) {
            id = UUID()
            self.report = report
        }
    }

    private let log = Logger(subsystem: Bundle.main.bundleIdentifier ?? "SHAFT", category: "Location")
    private let pairedClient: () -> APIClient?
    private let defaults = UserDefaults.standard
    private var client: APIClient?
    private var manager: CLLocationManager?
    private var monitoring = false
    private var requestingAlways = false
    private var needsInitialFix = false
    private var initialFixManager: CLLocationManager?
    /// The places the server last listed (`LocationState.places`).
    private var watched: [WatchedPlace] = []
    private var hasWatchedPlaces = false
    static let placePrefix = "shaft.place."
    /// iOS monitors at most 20 regions per app.
    static let maxWatched = 20
    private var geocoding: MKReverseGeocodingRequest?
    private var syncing = false
    #if os(iOS)
    private var messagePosts = 0
    private var lastAccessCheck: Date?
    private var lastAccessUpdate: Date?
    private var messageAccessRefresh: Task<Void, Never>?
    private var messageAccessGeneration = 0
    private var messageDeletionGeneration = 0
    private var lastMessageFix: LocationReport?
    private var lastNamedFix: LocationReport?
    private var messagePermissionRequested = false
    private struct BackgroundPost: Codable {
        let state: ArrivalDetection
        let date: Date
    }

    private var backgroundPostInFlight = false
    private var backgroundPostFailed = false
    private(set) var car: LocationState.Car?
    private(set) var carWaiting = false
    /// A car connection the server does not have yet: sent again while it can still fire a reminder.
    private var pendingCar: Date?
    /// The app's own, for the Shortcuts action, which iOS runs in the app with no view around it.
    private static weak var current: LocationSharing?
    var supportsMessageLocation: Bool { UIDevice.current.userInterfaceIdiom == .phone }
    private(set) var sendWithMessages = true
    var arrivalDetection: ArrivalDetection {
        ArrivalDetection(isEnabled: isEnabled, isAlways: authorization == .authorizedAlways)
    }
    var waitingPlaces: [String] { watched.map(\.id) }
    var arrivalPermissionPending: Bool { isEnabled && authorization == .notDetermined && requestingAlways }
    var arrivalFixNeedsSettings: Bool { arrivalDetection == .permission && authorization != .notDetermined }

    /// Returns true when the operator needs to change the permission in Settings. iOS asks for Always once and then
    /// ignores the request without a word: still in front a moment later, with no question shown, means Settings.
    func fixArrivalDetection() async -> Bool {
        if !isEnabled {
            setEnabled(true)
            if whenInUseOnly {
                try? await Task.sleep(for: .seconds(1))
                return whenInUseOnly && phoneSceneIsActive
            }
            return permissionDenied
        }
        if authorization == .notDetermined {
            askPermission()
            return false
        }
        return arrivalDetection != .on
    }

    func takeArrivalOffer(using client: APIClient, isDemo: Bool) -> Bool {
        guard client === self.client, client === pairedClient(), supportsMessageLocation,
              !isUnsupported, !deletionPending, !arrivalPermissionPending else { return false }
        let key = preferenceKey(client)
        let setupOffered = defaults.bool(forKey: key + ".arrivalSetupOffered")
        let offered = Set(defaults.stringArray(forKey: key + ".arrivalPlacesOffered") ?? [])
        let hasAccess = instances?.isEmpty == false
        let waiting = waitingPlaces
        guard ArrivalDetection.shouldOffer(arrivalDetection, hasAccess: hasAccess, setupOffered: setupOffered,
                                           waiting: waiting, offered: offered, isDemo: isDemo) else { return false }
        if hasAccess, !setupOffered { defaults.set(true, forKey: key + ".arrivalSetupOffered") }
        if let place = waiting.first(where: { !offered.contains($0) }) {
            defaults.set(Array(offered.union([place])), forKey: key + ".arrivalPlacesOffered")
        }
        return true
    }

    func takeCarOffer(using client: APIClient) -> Bool {
        guard client === self.client, client === pairedClient(), supportsMessageLocation,
              !isUnsupported, !deletionPending, !arrivalPermissionPending, car == nil else { return false }
        let key = preferenceKey(client)
        guard !defaults.bool(forKey: key + ".carSeen") else { return false }   // set up, only not used today
        let setup = instances?.isEmpty == false && !defaults.bool(forKey: key + ".carSetupOffered")
        let waiting = carWaiting && !defaults.bool(forKey: key + ".carWaitingOffered")
        guard setup || waiting else { return false }
        if instances?.isEmpty == false { defaults.set(true, forKey: key + ".carSetupOffered") }
        if carWaiting { defaults.set(true, forKey: key + ".carWaitingOffered") }
        return true
    }

    /// The Shortcuts action. It joins the queue, so a deletion waits for it and drops what was not sent. A phone just
    /// joined to the car often has no network for a moment: ask again while iOS lets the action run, then whenever
    /// something wakes the app (a larger move, a watched place, opening it).
    static func reportCarConnection(at: Date) async {
        guard let sharing = current else { return }
        await sharing.reportCar(at: at)
    }

    private func reportCar(at: Date) async {
        updateSession()
        guard let client, client === pairedClient(), isEnabled, !deletionPending else { return }
        pendingCar = at
        defaults.set(at, forKey: preferenceKey(client) + ".pendingCar")
        keepTryingCar(at)
        for _ in 0..<40 where pendingCar == at {     // iOS keeps the app running while the action does
            guard (try? await Task.sleep(for: .seconds(0.5))) != nil else { return }
        }
    }

    /// While the app runs, until it is sent or too old (`sendCar` drops it). Suspended, it goes on at the next wake.
    /// A task of its own: iOS may cancel the action.
    private func keepTryingCar(_ at: Date) {
        Task { [weak self] in
            var waits = [0.5, 3, 6, 10][...]
            while let self, pendingCar == at {
                retryPending()
                try? await Task.sleep(for: .seconds(waits.popFirst() ?? 30))
            }
        }
    }

    private func sendCar(_ at: Date, using client: APIClient) async {
        if CarConnection.isCurrent(at, now: Date()) {
            do {
                let state = try await client.reportCarConnection(at: at)
                guard isEnabled, client === pairedClient() else { return }
                apply(state, using: client)
                updateMonitoring()
            } catch {
                guard let error = APIError.from(error), CarConnection.isRefused(error) else { return }
            }
        }
        guard isEnabled, client === pairedClient(), pendingCar == at else { return }
        pendingCar = nil
        defaults.removeObject(forKey: preferenceKey(client) + ".pendingCar")
    }

    private func reportArrivalDetectionIfNeeded() async {
        guard supportsMessageLocation, let client, client === pairedClient(), !isUnsupported,
              !deletionPending, !arrivalPermissionPending, !backgroundPostInFlight else { return }
        let key = preferenceKey(client) + ".lastBackgroundPost"
        let state = arrivalDetection
        let last = read(BackgroundPost.self, key: key).map { (state: $0.state, date: $0.date) }
        guard backgroundPostFailed || ArrivalDetection.shouldReport(state, last: last, now: Date()) else { return }
        backgroundPostInFlight = true
        do {
            let result = try await client.reportLocationBackground(state)
            if client === pairedClient(), client === self.client, !deletionPending {
                backgroundPostFailed = false
                let posted = BackgroundPost(state: state, date: Date())
                defaults.set(try? JSONEncoder().encode(posted), forKey: key)
                apply(result, using: client)
                updateMonitoring()
            }
        } catch {
            // A server without this route yet (404) included: it may be updated while the app stays in memory.
            if client === pairedClient(), client === self.client { backgroundPostFailed = true }
        }
        backgroundPostInFlight = false
        if deletionPending || retryRequested { retryPending() }
        // A failed post for the current state waits for the next activation. A changed state goes out now.
        if client !== self.client || state != arrivalDetection {
            await reportArrivalDetectionIfNeeded()
        }
    }

    /// How long the list of instances that may see the location is believed before a message reads it again. The
    /// server checks every read itself, so an old list never shows the location to anyone.
    private static let accessKept: TimeInterval = 600

    /// On the iPhone's screen or the car's: speaking in the car is using the app too, with the phone locked.
    private var isInUse: Bool {
        UIApplication.shared.connectedScenes.contains {
            [.foregroundActive, .foregroundInactive].contains($0.activationState)
        }
    }

    /// The system's question is for the phone in his hand, never for the driver.
    private var phoneSceneIsActive: Bool {
        UIApplication.shared.connectedScenes.contains { $0 is UIWindowScene && $0.activationState == .foregroundActive }
    }

    func setSendWithMessages(_ enabled: Bool) {
        guard let client, client === pairedClient() else { return }
        sendWithMessages = enabled
        defaults.set(enabled, forKey: preferenceKey(client) + ".sendWithMessages")
    }

    func messageLocation(using client: APIClient) -> MessageLocation {
        MessageLocation { [weak self] instance in
            try await self?.reportForMessage(to: instance, using: client)
        }
    }

    private func mayReportForMessage(to instance: String, using client: APIClient) -> Bool {
        client === pairedClient() && client === self.client && supportsMessageLocation
            && MessageLocation.shouldAttach(enabled: sendWithMessages, active: isInUse,
                                            deletionPending: deletionPending, instances: instances, instance: instance)
    }

    private func refreshMessageAccessIfNeeded(includeWaitingPlaces: Bool = false) async {
        guard supportsMessageLocation, sendWithMessages || includeWaitingPlaces, isInUse, !deletionPending else {
            return
        }
        if let messageAccessRefresh {
            await messageAccessRefresh.value
            return
        }
        let now = Date()
        if sendWithMessages {
            guard MessageLocation.shouldRefreshAccess(lastCheck: lastAccessCheck, lastUpdate: lastAccessUpdate,
                                                      now: now, keptFor: Self.accessKept) else { return }
        } else if let lastAccessCheck, now.timeIntervalSince(lastAccessCheck) < Self.accessKept {
            return
        }
        let generation = messageAccessGeneration
        let task = Task { await refresh() }
        messageAccessRefresh = task
        await task.value
        if generation == messageAccessGeneration { messageAccessRefresh = nil }
    }

    private func reportForMessage(to instance: String, using client: APIClient) async throws {
        guard client === self.client, client === pairedClient(), supportsMessageLocation,
              sendWithMessages, isInUse, !deletionPending, !Task.isCancelled else { return }
        let generation = messageDeletionGeneration
        await refreshMessageAccessIfNeeded()
        try await MessageLocation.reportIfEligible(eligible: {
            generation == self.messageDeletionGeneration
                && self.mayReportForMessage(to: instance, using: client)
                && self.lastAccessUpdate.map { Date().timeIntervalSince($0) < Self.accessKept } == true
        }, fix: {
            await self.fixForMessage()
        }, post: { report in
            guard self.authorization == .authorizedAlways || self.whenInUseOnly else { return }
            try await self.postMessageReport(report, using: client)
        })
    }

    private func fixForMessage() async -> LocationReport? {
        prepareManager()
        if authorization == .notDetermined {
            if !messagePermissionRequested, phoneSceneIsActive {
                messagePermissionRequested = true
                manager?.requestWhenInUseAuthorization()
            }
            return nil
        }
        guard authorization == .authorizedAlways || whenInUseOnly else { return nil }
        let cached = [lastMessageFix, manager?.location.map { Self.messageReport($0) }]
            .compactMap { $0 }.filter { MessageLocation.isFresh($0, now: Date()) }
            .max { $0.at < $1.at }
        if var cached {
            if let named = lastNamedFix, named.at == cached.at, named.latitude == cached.latitude,
               named.longitude == cached.longitude {
                cached.place = named.place
            }
            return cached
        }
        return await MessageFixRequest().fix()
    }

    private func postMessageReport(_ report: LocationReport, using client: APIClient) async throws {
        lastMessageFix = report
        // Do not wait for reverse geocoding. The fix itself carries its observation time.
        messagePosts += 1
        defer {
            messagePosts -= 1
            if deletionPending || retryRequested { retryPending() }
        }
        let state = try await client.reportLocation(report)
        guard client === pairedClient(), !deletionPending else { return }
        apply(state, using: client)
        lastSentAt = Date()
    }

    fileprivate static func messageReport(_ fix: CLLocation) -> LocationReport {
        LocationReport(latitude: fix.coordinate.latitude, longitude: fix.coordinate.longitude,
                       accuracyM: fix.horizontalAccuracy, at: fix.timestamp, kind: .moved)
    }
    #endif
    private var retryRequested = false
    private var lastSent: LocationFilter.SentPoint?
    private var optInAt: Date?
    private var pendingReports: [PendingReport] = []
    private var retentionDays = 7
    /// An instance's "Your location" switched on while this pairing's deletion was still pending: sharing turns on once
    /// the deletion lands.
    private var enableAfterDeletion = false

    private(set) var isEnabled = false
    private(set) var authorization: CLAuthorizationStatus = .notDetermined
    private(set) var isUnsupported = false
    private(set) var instances: [String]?
    private(set) var lastSentAt: Date?
    private(set) var lastError: String?
    private(set) var loadError: String?
    private(set) var forgetError: String?
    private(set) var isForgetting = false
    private(set) var deletionPending = false

    init(pairedClient: @escaping () -> APIClient?) {
        self.pairedClient = pairedClient
        super.init()
        #if os(iOS)
        Self.current = self
        #endif
    }

    /// The opt-in and filter history belong to the pairing that the operator opted in on.
    private nonisolated static func preferenceKey(_ client: APIClient) -> String {
        "location.\(client.credential.device)"
    }

    private func preferenceKey(_ client: APIClient) -> String { Self.preferenceKey(client) }

    func updateSession() {
        let current = pairedClient()
        guard client !== current else { return }
        stopMonitoring()
        client = current
        #if os(iOS)
        sendWithMessages = true
        lastAccessCheck = nil
        lastAccessUpdate = nil
        messageAccessGeneration += 1
        messageDeletionGeneration += 1
        messageAccessRefresh?.cancel()
        messageAccessRefresh = nil
        lastMessageFix = nil
        lastNamedFix = nil
        messagePermissionRequested = false
        backgroundPostFailed = false
        car = nil
        carWaiting = false
        pendingCar = nil
        #endif
        isEnabled = false
        deletionPending = false
        enableAfterDeletion = false
        optInAt = nil
        pendingReports = []
        lastSent = nil
        lastSentAt = nil
        isUnsupported = false
        instances = nil
        watched = []
        hasWatchedPlaces = false
        lastError = nil
        loadError = nil
        forgetError = nil
        isForgetting = false
        guard let current else { return }
        let key = preferenceKey(current)
        #if os(iOS)
        sendWithMessages = defaults.object(forKey: key + ".sendWithMessages") as? Bool ?? true
        #endif
        retentionDays = defaults.object(forKey: key + ".retentionDays") as? Int ?? 7
        deletionPending = defaults.bool(forKey: key + ".deletionPending")
        if deletionPending {
            // Finish the local opt-out if the app quit after recording the deletion.
            clearLocalSharing(key)
        } else if defaults.bool(forKey: key) {
            isEnabled = true
            // Pairings enabled before this version start rejecting cached fixes at migration.
            let start = defaults.object(forKey: key + ".optInAt") as? Date ?? Date()
            optInAt = start
            defaults.set(start, forKey: key + ".optInAt")
            lastSent = read(LocationFilter.SentPoint.self, key: key + ".lastSent")
            lastSentAt = lastSent?.sentAt
            pendingReports = read([PendingReport].self, key: key + ".pendingReports") ?? []
            #if os(iOS)
            pendingCar = defaults.object(forKey: key + ".pendingCar") as? Date
            if let pendingCar { keepTryingCar(pendingCar) }
            #endif
            prepareManager()
        }
        updateMonitoring()
        retryPending()
        #if os(iOS)
        if supportsMessageLocation { requestPermissionIfNeeded() }
        Task { await refreshMessageAccessIfNeeded(includeWaitingPlaces: true) }
        Task { await reportArrivalDetectionIfNeeded() }
        #endif
    }

    func refresh() async {
        updateSession()
        guard let client else { return }
        if deletionPending {
            retryPending()
            return
        }
        #if os(iOS)
        lastAccessCheck = Date()
        let generation = messageDeletionGeneration
        #endif
        prepareManager()
        requestPermissionIfNeeded()
        do {
            let state = try await client.location()
            guard client === pairedClient(), !Task.isCancelled, !deletionPending else { return }
            #if os(iOS)
            guard generation == messageDeletionGeneration else { return }   // read before a deletion since done
            #endif
            apply(state, using: client)
            updateMonitoring()
        } catch {
            guard client === pairedClient(), !Task.isCancelled, !deletionPending,
                  let error = APIError.from(error) else { return }
            if error.status == 404 { markUnsupported() } else { loadError = error.message }
        }
        retryPending()
    }

    func setEnabled(_ enabled: Bool) {
        guard let client, client === pairedClient(), enabled != isEnabled else { return }
        let key = preferenceKey(client)
        if !enabled {
            enableAfterDeletion = false
            defaults.set(true, forKey: key + ".deletionPending")
            deletionPending = true
            #if os(iOS)
            messageDeletionGeneration += 1
            #endif
            clearLocalSharing(key)
            stopMonitoring()
            forget()
            return
        }
        guard !isUnsupported, !deletionPending else { return }
        let start = Date()
        defaults.set(start, forKey: key + ".optInAt")
        defaults.set(true, forKey: key)
        optInAt = start
        isEnabled = true
        prepareManager()
        needsInitialFix = true
        requestingAlways = authorization == .notDetermined || whenInUseOnly
        defaults.removeObject(forKey: key + ".reasked")
        requestPermissionIfNeeded(explicit: true)
        requestAlwaysIfReady()
        updateMonitoring()
        requestInitialFixIfReady()
        #if os(iOS)
        Task { await reportArrivalDetectionIfNeeded() }
        #endif
    }

    /// An instance's "Your location" switched on: this device shares too, which asks for the system's permission if
    /// it was never asked. Sharing already on only asks again when the system has not been asked yet.
    /// `client` is the one the grant went through: a grant that lands after the app moved to another server changes
    /// nothing here.
    func shareForInstanceAccess(using client: APIClient) {
        updateSession()
        guard client === self.client, client === pairedClient() else { return }
        prepareManager()
        if deletionPending {
            enableAfterDeletion = true
        } else if isEnabled {
            requestPermissionIfNeeded(explicit: true)
        } else {
            setEnabled(true)
        }
    }

    #if os(iOS)
    func messageAccessChanged(using client: APIClient) {
        guard supportsMessageLocation, client === pairedClient(), client === self.client else { return }
        instances = nil
        lastAccessUpdate = nil
        lastAccessCheck = nil
        messageAccessGeneration += 1
        messageAccessRefresh?.cancel()
        let generation = messageAccessGeneration
        let task = Task { await refresh() }
        messageAccessRefresh = task
        Task {
            await task.value
            if generation == messageAccessGeneration { messageAccessRefresh = nil }
        }
    }
    #endif

    /// The operator's own "Allow location access" (sharing on, the system not asked or an Allow Once expired).
    func askPermission() {
        prepareManager()
        requestPermissionIfNeeded(explicit: true)
    }

    /// The system's location permission refused, or restricted by the device's management or Screen Time: only the
    /// system's settings can change it, so the panes point there (`settingsURL`).
    var permissionDenied: Bool { authorization == .denied || authorization == .restricted }

    #if os(macOS)
    /// Read even when location sharing has never made a manager.
    var systemAuthorization: CLAuthorizationStatus {
        manager?.authorizationStatus ?? CLLocationManager().authorizationStatus
    }

    /// Asking from Permissions leaves the location sharing switch alone.
    func requestSystemAuthorization() {
        prepareManager()
        manager?.requestWhenInUseAuthorization()
    }
    #endif

    /// SHAFT's page in the system's settings: Settings › SHAFT › Location on the iPhone, System Settings › Privacy &
    /// Security › Location Services on the Mac.
    static var settingsURL: URL? {
        #if os(iOS)
        URL(string: UIApplication.openSettingsURLString)
        #else
        URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_LocationServices")
        #endif
    }

    /// Sharing on and the system not asked (turned on before this version asked, the permission reset in the system's
    /// settings, or an Allow Once expired): ask now, while the app is in front. The operator's own switch asks every
    /// time (`explicit`); coming to the front asks once per opt-in, so Allow Once never brings a prompt at each return.
    private func requestPermissionIfNeeded(explicit: Bool = false) {
        guard isEnabled, !deletionPending, authorization == .notDetermined, appIsActive, let client else { return }
        let reasked = preferenceKey(client) + ".reasked"
        if !explicit {
            guard !defaults.bool(forKey: reasked) else { return }
            defaults.set(true, forKey: reasked)
        }
        requestingAlways = true
        manager?.requestWhenInUseAuthorization()
    }

    /// Granted only while the app is in use: the iPhone then asks once more for Always. A Mac grants only Always.
    var whenInUseOnly: Bool {
        #if os(iOS)
        authorization == .authorizedWhenInUse
        #else
        false
        #endif
    }

    private var appIsActive: Bool {
        #if os(iOS)
        UIApplication.shared.applicationState == .active
        #else
        true
        #endif
    }

    func forget() {
        guard deletionPending else { return }
        retryPending()
    }

    private func clearLocalSharing(_ key: String) {
        defaults.set(false, forKey: key)
        defaults.removeObject(forKey: key + ".optInAt")
        defaults.removeObject(forKey: key + ".lastSent")
        defaults.removeObject(forKey: key + ".pendingReports")
        defaults.removeObject(forKey: key + ".reasked")
        isEnabled = false
        optInAt = nil
        pendingReports = []
        lastSent = nil
        lastSentAt = nil
        lastError = nil
        #if os(iOS)
        lastMessageFix = nil
        lastNamedFix = nil
        pendingCar = nil
        defaults.removeObject(forKey: key + ".pendingCar")
        defaults.removeObject(forKey: key + ".lastBackgroundPost")
        #endif
    }

    private var hasPending: Bool {
        guard isEnabled else { return false }
        #if os(iOS)
        if pendingCar != nil { return true }
        #endif
        return authorization == .authorizedAlways && !pendingReports.isEmpty
    }

    private func retryPending() {
        guard let client, client === pairedClient(), deletionPending || hasPending else { return }
        // A DELETE waits for any POST already on the wire, even across a session change.
        #if os(iOS)
        guard messagePosts == 0, !deletionPending || !backgroundPostInFlight else {
            retryRequested = true
            return
        }
        #endif
        guard !syncing else {
            retryRequested = true
            return
        }
        let deleting = deletionPending
        syncing = true
        isForgetting = deleting
        if deleting {
            forgetError = nil
            loadError = nil
        }
        #if os(iOS)
        let background = BackgroundTask(name: deleting ? "Forget location" : "Share location")
        #endif
        let sync = Task {
            defer {
                #if os(iOS)
                background.end()
                #endif
                syncing = false
                isForgetting = false
                if retryRequested {
                    retryRequested = false
                    retryPending()
                }
            }
            if deleting {
                await deleteHistory(using: client)
            } else {
                await sendPending(using: client)
            }
        }
        #if os(iOS)
        background.onExpiration = { [weak self] in
            sync.cancel()
            self?.geocoding?.cancel()
            if !deleting, client === self?.pairedClient(), self?.isEnabled == true {
                self?.lastError = "Location sharing was interrupted."
            }
        }
        #else
        _ = sync
        #endif
    }

    private func deleteHistory(using client: APIClient) async {
        guard client === pairedClient(), deletionPending else { return }
        do {
            try Task.checkCancellation()
            let result = try await client.forgetLocation()
            guard client === pairedClient() else { return }
            apply(result.state, using: client)
        } catch {
            guard client === pairedClient() else { return }
            let error = APIError.from(error)
            guard error?.status == 404 else {
                forgetError = error?.message ?? "Location deletion was interrupted."
                return
            }
            markUnsupported()
        }
        defaults.removeObject(forKey: preferenceKey(client) + ".deletionPending")
        deletionPending = false
        if enableAfterDeletion, !isUnsupported {
            enableAfterDeletion = false
            setEnabled(true)
        }
        #if os(iOS)
        Task { await reportArrivalDetectionIfNeeded() }
        #endif
    }

    private func apply(_ state: LocationState, using client: APIClient) {
        isUnsupported = false
        loadError = nil
        instances = state.instances
        #if os(iOS)
        lastAccessCheck = Date()
        lastAccessUpdate = lastAccessCheck
        car = state.car
        if car != nil { defaults.set(true, forKey: preferenceKey(client) + ".carSeen") }
        carWaiting = state.carWaiting
        #endif
        retentionDays = state.days
        if let places = state.places { watched = places }
        hasWatchedPlaces = true
        updatePlaces()
        defaults.set(state.days, forKey: preferenceKey(client) + ".retentionDays")
    }

    private func prepareManager() {
        guard manager == nil else { return }
        let manager = CLLocationManager()
        self.manager = manager
        authorization = manager.authorizationStatus
        manager.delegate = self
    }

    private func requestAlwaysIfReady() {
        guard requestingAlways, isEnabled, whenInUseOnly,
              appIsActive else { return }
        requestingAlways = false
        manager?.requestAlwaysAuthorization()
    }

    func becameActive() {
        updateSession()
        requestPermissionIfNeeded()
        requestAlwaysIfReady()
        requestInitialFixIfReady()
        retryPending()
        #if os(iOS)
        Task { await refreshMessageAccessIfNeeded(includeWaitingPlaces: true) }
        Task { await reportArrivalDetectionIfNeeded() }
        #endif
    }

    private func requestInitialFixIfReady() {
        guard needsInitialFix, monitoring, appIsActive else { return }
        needsInitialFix = false
        let manager = CLLocationManager()
        initialFixManager = manager
        manager.delegate = self
        manager.requestLocation()
    }

    private func updateMonitoring() {
        guard isEnabled, !isUnsupported, authorization == .authorizedAlways else {
            if monitoring { stopMonitoring() }
            return
        }
        guard !monitoring, let manager else { return }
        monitoring = true
        if CLLocationManager.significantLocationChangeMonitoringAvailable() {
            manager.startMonitoringSignificantLocationChanges()
        }
        #if os(iOS)
        manager.startMonitoringVisits()
        #endif
        updatePlaces()
    }

    private func stopMonitoring() {
        requestingAlways = false
        needsInitialFix = false
        initialFixManager?.stopUpdatingLocation()
        initialFixManager = nil
        geocoding?.cancel()
        manager?.stopMonitoringSignificantLocationChanges()
        #if os(iOS)
        manager?.stopMonitoringVisits()
        #endif
        monitoring = false
        updatePlaces()
    }

    /// The watched places as iOS region monitoring has them: the nearest `maxWatched` to the last fix sent, while
    /// sharing runs; none otherwise. Replace persisted regions when their entry or exit flags differ.
    private func updatePlaces() {
        #if os(iOS)
        guard let manager, !monitoring || hasWatchedPlaces else { return }
        let wanted = monitoring && CLLocationManager.isMonitoringAvailable(for: CLCircularRegion.self)
            ? nearest(watched) : []
        let moments = Dictionary(wanted.map { (Self.placePrefix + $0.id, $0.moment) }, uniquingKeysWith: { first, _ in first })
        var have = Set<String>()
        for region in manager.monitoredRegions where region.identifier.hasPrefix(Self.placePrefix) {
            if let moment = moments[region.identifier], region.notifyOnEntry, region.notifyOnExit == (moment == .leave) {
                have.insert(region.identifier)
            } else {
                manager.stopMonitoring(for: region)
            }
        }
        for place in wanted where have.insert(Self.placePrefix + place.id).inserted {
            let region = CLCircularRegion(
                center: CLLocationCoordinate2D(latitude: place.latitude, longitude: place.longitude),
                radius: min(place.radiusM, manager.maximumRegionMonitoringDistance),
                identifier: Self.placePrefix + place.id)
            region.notifyOnEntry = true
            region.notifyOnExit = place.moment == .leave
            manager.startMonitoring(for: region)
        }
        #endif
    }

    private func nearest(_ places: [WatchedPlace]) -> [WatchedPlace] {
        let anchor = lastSent.map { CLLocation(latitude: $0.latitude, longitude: $0.longitude) } ?? manager?.location
        guard places.count > Self.maxWatched, let here = anchor else { return Array(places.prefix(Self.maxWatched)) }
        return Array(places.sorted {
            here.distance(from: CLLocation(latitude: $0.latitude, longitude: $0.longitude))
                < here.distance(from: CLLocation(latitude: $1.latitude, longitude: $1.longitude))
        }.prefix(Self.maxWatched))
    }

    private func markUnsupported() {
        isUnsupported = true
        instances = nil
        stopMonitoring()
    }

    func locationManagerDidChangeAuthorization(_ manager: CLLocationManager) {
        guard manager === self.manager else { return }
        authorization = manager.authorizationStatus
        #if os(iOS)
        if authorization != .notDetermined { messagePermissionRequested = false }
        #endif
        requestAlwaysIfReady()
        updateMonitoring()
        requestInitialFixIfReady()
        retryPending()
        #if os(iOS)
        Task { await reportArrivalDetectionIfNeeded() }
        #endif
    }

    func locationManager(_ manager: CLLocationManager, didUpdateLocations locations: [CLLocation]) {
        let isInitialFix = manager === initialFixManager
        guard isInitialFix || manager === self.manager else { return }
        if isInitialFix { initialFixManager = nil }
        guard let fix = locations.last else { return }
        let report = LocationReport(latitude: fix.coordinate.latitude, longitude: fix.coordinate.longitude,
                                    accuracyM: fix.horizontalAccuracy, at: fix.timestamp, kind: .moved)
        enqueue(report, isInitialFix: isInitialFix)
        updatePlaces()
        #if os(iOS)
        if pendingCar != nil { retryPending() }
        #endif
    }

    #if os(iOS)
    /// Entered a watched place: the circle itself, reported at once (each entry queued, none dropped).
    func locationManager(_ manager: CLLocationManager, didEnterRegion region: CLRegion) {
        reportCrossing(region, kind: .moved, from: manager)
    }

    func locationManager(_ manager: CLLocationManager, didExitRegion region: CLRegion) {
        guard region.notifyOnExit else { return }
        reportCrossing(region, kind: .left, from: manager)
    }

    func locationManager(_ manager: CLLocationManager, didStartMonitoringFor region: CLRegion) {
        guard manager === self.manager, monitoring, region.notifyOnExit,
              region.identifier.hasPrefix(Self.placePrefix) else { return }
        // A reminder may be set after the operator has already entered the circle.
        manager.requestState(for: region)
    }

    func locationManager(_ manager: CLLocationManager, didDetermineState state: CLRegionState, for region: CLRegion) {
        guard state == .inside, region.notifyOnExit else { return }
        reportCrossing(region, kind: .moved, from: manager)
    }

    private func reportCrossing(_ region: CLRegion, kind: LocationReport.Kind, from manager: CLLocationManager) {
        guard manager === self.manager, monitoring, region.identifier.hasPrefix(Self.placePrefix),
              let circle = region as? CLCircularRegion else { return }
        let report = LocationReport(latitude: circle.center.latitude, longitude: circle.center.longitude,
                                    accuracyM: circle.radius, at: Date(), kind: kind)
        enqueue(report, unthrottled: true)
    }

    func locationManager(_ manager: CLLocationManager, monitoringDidFailFor region: CLRegion?, withError error: any Error) {
        guard manager === self.manager, region?.identifier.hasPrefix(Self.placePrefix) == true else { return }
        log.warning("A watched place could not be monitored: \(error.localizedDescription, privacy: .public)")
    }
    #endif

    #if os(iOS)
    func locationManager(_ manager: CLLocationManager, didVisit visit: CLVisit) {
        guard manager === self.manager,
              let report = LocationFilter.visit(latitude: visit.coordinate.latitude, longitude: visit.coordinate.longitude,
                                                accuracyM: visit.horizontalAccuracy, arrival: visit.arrivalDate,
                                                departure: visit.departureDate) else { return }
        enqueue(report)
    }
    #endif

    func locationManager(_ manager: CLLocationManager, didFailWithError error: any Error) {
        guard manager === initialFixManager || manager === self.manager else { return }
        if manager === initialFixManager { initialFixManager = nil }
        if monitoring { lastError = error.localizedDescription }
    }

    private func enqueue(_ observation: LocationReport, isInitialFix: Bool = false, unthrottled: Bool = false) {
        guard monitoring, let client, client === pairedClient(), let optInAt,
              let report = LocationFilter.observedSinceOptIn(observation, optInAt: optInAt,
                                                             requested: isInitialFix) else { return }
        let now = Date()
        let cutoff = retentionCutoff(now: now)
        guard report.at >= cutoff else { return }
        let previous = pendingReports.last.flatMap { entry in
            entry.report.at >= cutoff ? LocationFilter.SentPoint(report: entry.report, sentAt: entry.report.at) : nil
        } ?? lastSent
        let shouldSend = unthrottled ? LocationFilter.shouldSendRegionEvent(report)
            : LocationFilter.shouldSend(report, lastSent: isInitialFix ? nil : previous, now: now)
        guard shouldSend else { return }
        pendingReports.removeAll { $0.report.at < cutoff }
        pendingReports.append(PendingReport(report: report))
        if pendingReports.count > 200 { pendingReports.removeFirst(pendingReports.count - 200) }
        savePending(using: client)
        retryPending()
    }

    private func sendPending(using client: APIClient) async {
        #if os(iOS)
        var tried: Date?
        #endif
        while !Task.isCancelled, isEnabled, client === pairedClient() {
            #if os(iOS)
            if let car = pendingCar, car != tried {     // before the fixes: it soon expires
                tried = car
                await sendCar(car, using: client)
                continue
            }
            #endif
            guard authorization == .authorizedAlways else { return }
            let cutoff = retentionCutoff(now: Date())
            let count = pendingReports.count
            pendingReports.removeAll { $0.report.at < cutoff }
            if pendingReports.count != count { savePending(using: client) }
            guard let entry = pendingReports.first else { return }
            var report = entry.report
            report.place = await place(for: CLLocation(latitude: report.latitude, longitude: report.longitude))
            guard !Task.isCancelled, isEnabled, authorization == .authorizedAlways,
                  client === pairedClient() else { return }
            guard pendingReports.first?.id == entry.id else { continue }
            #if os(iOS)
            if report.place != nil { lastNamedFix = report }
            #endif
            do {
                let state = try await client.reportLocation(report)
                guard isEnabled, client === pairedClient() else { return }
                let point = LocationFilter.SentPoint(report: report, sentAt: Date())
                lastSent = point
                lastSentAt = point.sentAt
                defaults.set(try? JSONEncoder().encode(point), forKey: preferenceKey(client) + ".lastSent")
                apply(state, using: client)
                lastError = nil
                updateMonitoring()
            } catch {
                guard isEnabled, client === pairedClient(), let error = APIError.from(error) else { return }
                if error.status == 400 {
                    log.warning("The server refused a queued location report (HTTP 400).")
                } else {
                    if error.status == 404 { markUnsupported() } else { lastError = error.message }
                    return
                }
            }
            // New observations can evict the head while a POST is in flight.
            pendingReports.removeAll { $0.id == entry.id }
            savePending(using: client)
        }
    }

    private func retentionCutoff(now: Date) -> Date {
        now.addingTimeInterval(-Double(retentionDays) * 86_400)
    }

    private func savePending(using client: APIClient) {
        guard let data = try? JSONEncoder().encode(pendingReports) else {
            log.error("Could not encode the pending location reports.")
            return
        }
        defaults.set(data, forKey: preferenceKey(client) + ".pendingReports")
    }

    private func read<Value: Decodable>(_ type: Value.Type, key: String) -> Value? {
        defaults.data(forKey: key).flatMap { try? JSONDecoder().decode(type, from: $0) }
    }

    private func place(for fix: CLLocation) async -> LocationReport.Place? {
        guard let request = MKReverseGeocodingRequest(location: fix) else { return nil }
        geocoding = request
        defer { geocoding = nil }
        guard let item = try? await request.mapItems.first else { return nil }
        return LocationReport.Place(name: item.name, address: item.address?.fullAddress,
                                    locality: item.addressRepresentations?.cityName,
                                    country: item.addressRepresentations?.regionName)
    }
}

#if os(iOS)
/// One foreground fix. Cancelling the stream's reader stops the request even without a delegate callback.
@MainActor
private final class MessageFixRequest: NSObject, @preconcurrency CLLocationManagerDelegate {
    private let manager = CLLocationManager()
    private let stream = AsyncStream<LocationReport>.makeStream()

    func fix() async -> LocationReport? {
        manager.delegate = self
        manager.desiredAccuracy = kCLLocationAccuracyHundredMeters   // a road needs no better, and it comes sooner
        manager.requestLocation()
        defer {
            manager.stopUpdatingLocation()
            manager.delegate = nil
            stream.continuation.finish()
        }
        var reader = stream.stream.makeAsyncIterator()
        return await reader.next()
    }

    func locationManager(_ manager: CLLocationManager, didUpdateLocations locations: [CLLocation]) {
        if let report = locations.map({ LocationSharing.messageReport($0) })
            .filter({ MessageLocation.isFresh($0, now: Date()) }).max(by: { $0.at < $1.at }) {
            stream.continuation.yield(report)
        }
        stream.continuation.finish()
    }

    func locationManager(_ manager: CLLocationManager, didFailWithError error: any Error) {
        stream.continuation.finish()
    }
}
#endif
