import CoreLocation
import MapKit
import Observation
import OSLog
import SHAFTKit
import UIKit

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
    private var geocoding: MKReverseGeocodingRequest?
    private var syncing = false
    private var retryRequested = false
    private var lastSent: LocationFilter.SentPoint?
    private var optInAt: Date?
    private var pendingReports: [PendingReport] = []
    private var retentionDays = 7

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
        optInAt = nil
        pendingReports = []
        lastSent = nil
        lastSentAt = nil
        isUnsupported = false
        instances = nil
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
        requestingAlways = authorization == .notDetermined || authorization == .authorizedWhenInUse
        if authorization == .notDetermined { manager?.requestWhenInUseAuthorization() }
        requestAlwaysIfReady()
        updateMonitoring()
        requestInitialFixIfReady()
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
        let background = BackgroundTask(name: deleting ? "Forget location" : "Share location")
        let sync = Task {
            defer {
                background.end()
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
        background.onExpiration = { [weak self] in
            sync.cancel()
            self?.geocoding?.cancel()
            if !deleting, client === self?.pairedClient(), self?.isEnabled == true {
                self?.lastError = "Location sharing was interrupted."
            }
        }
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
    }

    private func apply(_ state: LocationState, using client: APIClient) {
        isUnsupported = false
        loadError = nil
        instances = state.instances
        retentionDays = state.days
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
        guard requestingAlways, isEnabled, authorization == .authorizedWhenInUse,
              UIApplication.shared.applicationState == .active else { return }
        requestingAlways = false
        manager?.requestAlwaysAuthorization()
    }

    func becameActive() {
        requestAlwaysIfReady()
        requestInitialFixIfReady()
        retryPending()
    }

    private func requestInitialFixIfReady() {
        guard needsInitialFix, monitoring, UIApplication.shared.applicationState == .active else { return }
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
        manager.startMonitoringVisits()
    }

    private func stopMonitoring() {
        requestingAlways = false
        needsInitialFix = false
        initialFixManager?.stopUpdatingLocation()
        initialFixManager = nil
        geocoding?.cancel()
        manager?.stopMonitoringSignificantLocationChanges()
        manager?.stopMonitoringVisits()
        monitoring = false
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
        guard isInitialFix || manager === self.manager else { return }
        if isInitialFix { initialFixManager = nil }
        guard let fix = locations.last else { return }
        let report = LocationReport(latitude: fix.coordinate.latitude, longitude: fix.coordinate.longitude,
                                    accuracyM: fix.horizontalAccuracy, at: fix.timestamp, kind: .moved)
        enqueue(report, isInitialFix: isInitialFix)
    }

    func locationManager(_ manager: CLLocationManager, didVisit visit: CLVisit) {
        guard manager === self.manager,
              let report = LocationFilter.visit(latitude: visit.coordinate.latitude, longitude: visit.coordinate.longitude,
                                                accuracyM: visit.horizontalAccuracy, arrival: visit.arrivalDate,
                                                departure: visit.departureDate) else { return }
        enqueue(report)
    }

    func locationManager(_ manager: CLLocationManager, didFailWithError error: any Error) {
        guard manager === initialFixManager || manager === self.manager else { return }
        if manager === initialFixManager { initialFixManager = nil }
        if monitoring { lastError = error.localizedDescription }
    }

    private func enqueue(_ observation: LocationReport, isInitialFix: Bool = false) {
        guard monitoring, let client, client === pairedClient(), let optInAt,
              let report = LocationFilter.observedSinceOptIn(observation, optInAt: optInAt,
                                                             requested: isInitialFix) else { return }
        let now = Date()
        let cutoff = retentionCutoff(now: now)
        guard report.at >= cutoff else { return }
        let previous = pendingReports.last.flatMap { entry in
            entry.report.at >= cutoff ? LocationFilter.SentPoint(report: entry.report, sentAt: entry.report.at) : nil
        } ?? lastSent
        guard LocationFilter.shouldSend(report, lastSent: isInitialFix ? nil : previous, now: now) else { return }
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
