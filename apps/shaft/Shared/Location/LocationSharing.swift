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
/// On the iPhone it also watches the places whose reminders wait for his arrival (the server's `places`, iOS region
/// monitoring, the nearest `maxWatched`): entering one asks for a fresh fix and reports it at once, so the reminder
/// fires on arrival rather than at the next visit or larger move.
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
    /// The fix asked for on entering a watched place; it is reported whatever the throttle says.
    private var arrivalFixManager: CLLocationManager?
    /// The places the server last listed (`LocationState.places`).
    private var watched: [WatchedPlace] = []
    static let placePrefix = "shaft.place."
    /// iOS monitors at most 20 regions per app.
    static let maxWatched = 20
    private var geocoding: MKReverseGeocodingRequest?
    private var syncing = false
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
    }

    /// The opt-in and filter history belong to the pairing that the operator opted in on.
    private func preferenceKey(_ client: APIClient) -> String {
        "location.\(client.credential.device)"
    }

    func updateSession() {
        let current = pairedClient()
        guard client !== current else { return }
        stopMonitoring()
        client = current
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
        lastError = nil
        loadError = nil
        forgetError = nil
        isForgetting = false
        guard let current else { return }
        let key = preferenceKey(current)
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
            prepareManager()
        }
        updateMonitoring()
        retryPending()
    }

    func refresh() async {
        updateSession()
        guard let client else { return }
        if deletionPending {
            retryPending()
            return
        }
        prepareManager()
        requestPermissionIfNeeded()
        loadError = nil
        do {
            let state = try await client.location()
            guard client === pairedClient(), !Task.isCancelled, !deletionPending else { return }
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

    /// The operator's own "Allow location access" (sharing on, the system not asked or an Allow Once expired).
    func askPermission() {
        prepareManager()
        requestPermissionIfNeeded(explicit: true)
    }

    /// The system's location permission refused, or restricted by the device's management or Screen Time: only the
    /// system's settings can change it, so the panes point there (`settingsURL`).
    var permissionDenied: Bool { authorization == .denied || authorization == .restricted }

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
    }

    private func retryPending() {
        guard let client, client === pairedClient(),
              deletionPending || (isEnabled && authorization == .authorizedAlways && !pendingReports.isEmpty)
        else { return }
        // A DELETE waits for any POST already on the wire, even across a session change.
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
    }

    private func apply(_ state: LocationState, using client: APIClient) {
        isUnsupported = false
        loadError = nil
        instances = state.instances
        retentionDays = state.days
        if let places = state.places { watched = places }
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
        requestPermissionIfNeeded()
        requestAlwaysIfReady()
        requestInitialFixIfReady()
        retryPending()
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
        arrivalFixManager?.stopUpdatingLocation()
        arrivalFixManager = nil
        monitoring = false
        updatePlaces()
    }

    /// The watched places as iOS region monitoring has them: the nearest `maxWatched` to the last fix sent, while
    /// sharing runs; none otherwise. Regions iOS keeps from an earlier launch are matched by identifier.
    private func updatePlaces() {
        #if os(iOS)
        guard let manager else { return }
        let wanted = monitoring && CLLocationManager.isMonitoringAvailable(for: CLCircularRegion.self)
            ? nearest(watched) : []
        let ids = Set(wanted.map { Self.placePrefix + $0.id })
        for region in manager.monitoredRegions where region.identifier.hasPrefix(Self.placePrefix)
            && !ids.contains(region.identifier) {
            manager.stopMonitoring(for: region)
        }
        let have = Set(manager.monitoredRegions.map(\.identifier))
        for place in wanted where !have.contains(Self.placePrefix + place.id) {
            let region = CLCircularRegion(
                center: CLLocationCoordinate2D(latitude: place.latitude, longitude: place.longitude),
                radius: min(place.radiusM, manager.maximumRegionMonitoringDistance),
                identifier: Self.placePrefix + place.id)
            region.notifyOnEntry = true
            region.notifyOnExit = false
            manager.startMonitoring(for: region)
        }
        #endif
    }

    private func nearest(_ places: [WatchedPlace]) -> [WatchedPlace] {
        guard places.count > Self.maxWatched, let lastSent else { return Array(places.prefix(Self.maxWatched)) }
        let here = CLLocation(latitude: lastSent.latitude, longitude: lastSent.longitude)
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
        requestAlwaysIfReady()
        updateMonitoring()
        requestInitialFixIfReady()
        retryPending()
    }

    func locationManager(_ manager: CLLocationManager, didUpdateLocations locations: [CLLocation]) {
        let isInitialFix = manager === initialFixManager
        let isArrivalFix = manager === arrivalFixManager
        guard isInitialFix || isArrivalFix || manager === self.manager else { return }
        if isInitialFix { initialFixManager = nil }
        if isArrivalFix { arrivalFixManager = nil }
        guard let fix = locations.last else { return }
        let report = LocationReport(latitude: fix.coordinate.latitude, longitude: fix.coordinate.longitude,
                                    accuracyM: fix.horizontalAccuracy, at: fix.timestamp, kind: .moved)
        enqueue(report, isInitialFix: isInitialFix, unthrottled: isArrivalFix)
        if !isInitialFix, !isArrivalFix { updatePlaces() }
    }

    #if os(iOS)
    /// Entered a watched place: a fresh fix, reported at once (the server decides whether it is inside).
    func locationManager(_ manager: CLLocationManager, didEnterRegion region: CLRegion) {
        guard manager === self.manager, monitoring, region.identifier.hasPrefix(Self.placePrefix),
              arrivalFixManager == nil else { return }
        let fix = CLLocationManager()
        arrivalFixManager = fix
        fix.delegate = self
        fix.desiredAccuracy = kCLLocationAccuracyNearestTenMeters
        fix.requestLocation()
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
        guard manager === initialFixManager || manager === arrivalFixManager || manager === self.manager else { return }
        if manager === initialFixManager { initialFixManager = nil }
        if manager === arrivalFixManager { arrivalFixManager = nil }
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
        guard LocationFilter.shouldSend(report, lastSent: isInitialFix || unthrottled ? nil : previous, now: now)
        else { return }
        pendingReports.removeAll { $0.report.at < cutoff }
        pendingReports.append(PendingReport(report: report))
        if pendingReports.count > 200 { pendingReports.removeFirst(pendingReports.count - 200) }
        savePending(using: client)
        retryPending()
    }

    private func sendPending(using client: APIClient) async {
        while !Task.isCancelled, isEnabled, authorization == .authorizedAlways, client === pairedClient() {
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
