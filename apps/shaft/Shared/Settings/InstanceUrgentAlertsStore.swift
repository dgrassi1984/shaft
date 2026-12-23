import Foundation
import Observation
import SHAFTKit

/// An instance's urgent alerts (`GET /app/v1/urgent-alerts/<instance>`, `POST /app/v1/urgent-alerts/<instance>/cancel`).
@MainActor
@Observable
final class InstanceUrgentAlertsStore {
    struct ActionError: Equatable {
        let id: String
        let message: String
    }

    static let newerServerMessage = "This needs a newer SHAFT server. Update the server to manage urgent alerts here."

    let instance: String
    private(set) var alerts: [UrgentAlert]?
    private(set) var ended: [UrgentAlert] = []
    private(set) var devices: [UrgentAlerts.Device] = []
    private(set) var loading = false
    private(set) var loadError: String?
    private(set) var unsupported = false

    private(set) var cancelling: String?
    private(set) var cancelError: ActionError?

    @ObservationIgnored private let client: APIClient
    @ObservationIgnored private var loadGeneration = 0
    @ObservationIgnored private var refreshPending = false

    init(client: APIClient, instance: String) {
        self.client = client
        self.instance = instance
    }

    var busy: Bool {
        cancelling != nil
    }

    var unlistedCancelError: ActionError? {
        guard let cancelError, alerts?.contains(where: { $0.id == cancelError.id }) != true else { return nil }
        return cancelError
    }

    var hasEnabledIPhone: Bool {
        devices.contains { $0.platform == "ios" && $0.timeSensitive == "enabled" }
    }

    /// Plain note shown when no paired iPhone reports Time Sensitive Notifications enabled.
    var deviceNote: String? {
        guard alerts != nil, !hasEnabledIPhone else { return nil }
        let iosDevices = devices.filter { $0.platform == "ios" }
        if iosDevices.isEmpty {
            return "No paired iPhone reports Time Sensitive Notifications enabled, so a Focus may hold urgent alerts. "
                + "On a paired iPhone, allow them in Settings → Notifications → SHAFT → Time Sensitive Notifications "
                + "and in Settings → Focus."
        }
        if iosDevices.allSatisfy({ $0.timeSensitive == "unknown" }) {
            return "Your paired iPhone has not reported its Time Sensitive Notifications setting yet (update the "
                + "iPhone app), so a Focus may hold urgent alerts. Allow them in iPhone Settings → Notifications → "
                + "SHAFT → Time Sensitive Notifications and in Settings → Focus."
        }
        return "Time Sensitive Notifications are off for SHAFT on your paired iPhone, so a Focus may hold urgent "
            + "alerts. Turn them on in iPhone Settings → Notifications → SHAFT → Time Sensitive Notifications, and "
            + "allow them in Settings → Focus."
    }

    func load() async {
        if busy {
            refreshPending = true
            return
        }
        await performLoad()
    }

    private func performLoad() async {
        loadGeneration += 1
        let generation = loadGeneration
        loading = true
        defer { if generation == loadGeneration { loading = false } }
        do {
            let answer = try await client.urgentAlerts(instance)
            guard generation == loadGeneration else { return }
            apply(answer)
        } catch {
            guard generation == loadGeneration, !APIError.isCancellation(error) else { return }
            let failure = APIError.from(error)
            if failure?.status == 404 {
                unsupported = true
                loadError = Self.newerServerMessage
            } else {
                unsupported = false
                loadError = failure?.message ?? error.localizedDescription
            }
        }
    }

    private func drainPendingRefresh() async {
        guard refreshPending, !busy else { return }
        if Task.isCancelled {
            Task { await self.drainPendingRefresh() }
            return
        }
        refreshPending = false
        await performLoad()
    }

    @discardableResult
    func cancel(id: String) async -> Bool {
        guard !busy else { return false }
        cancelling = id
        cancelError = nil
        let succeeded: Bool
        do {
            let answer = try await client.cancelUrgentAlert(instance, id: id)
            show(answer)
            succeeded = true
        } catch {
            succeeded = false
            if !APIError.isCancellation(error) {
                let failure = APIError.from(error)
                if failure?.status == 404 || failure?.status == 409 {
                    refreshPending = false
                    await performLoad()
                    if alerts?.contains(where: { $0.id == id }) == true {
                        cancelError = ActionError(id: id, message: failure?.message ?? error.localizedDescription)
                    }
                } else {
                    cancelError = ActionError(id: id, message: failure?.message ?? error.localizedDescription)
                }
            }
        }
        cancelling = nil
        await drainPendingRefresh()
        return succeeded
    }

    /// The list a change answered with: newer than any load still on its way, which is dropped.
    private func show(_ answer: UrgentAlerts) {
        loadGeneration += 1
        loading = false
        apply(answer)
    }

    private func apply(_ answer: UrgentAlerts) {
        alerts = answer.alerts
        ended = answer.ended
        devices = answer.devices
        loadError = nil
        unsupported = false
    }

    func watchingLine(for alert: UrgentAlert) -> String? {
        guard !alert.words.isEmpty else { return nil }
        return "Watches for: \(alert.words.joined(separator: ", "))"
    }

    func askedLine(for alert: UrgentAlert) -> String? {
        let asked = alert.asked.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !asked.isEmpty else { return nil }
        return "You asked: \u{201C}\(asked)\u{201D}"
    }

    func activeMetadata(for alert: UrgentAlert) -> String {
        var parts = [alert.id]
        if let expiresAt = alert.expiresAt {
            parts.append("ends \(Self.formatDate(expiresAt))")
        }
        parts.append(Self.sentSummary(for: alert))
        return parts.joined(separator: " · ")
    }

    func endedMetadata(for alert: UrgentAlert) -> String {
        var parts = [alert.id]
        if let endedAt = alert.endedAt ?? alert.expiresAt {
            parts.append(Self.formatDate(endedAt))
        }
        switch alert.endedBy {
        case "operator": parts.append("cancelled by you")
        case "instance": parts.append("ended by \(instance)")
        case "expired": parts.append("expired")
        default: parts.append("ended")
        }
        parts.append("\(alert.sentCount) sent")
        return parts.joined(separator: " · ")
    }

    static func sentSummary(for alert: UrgentAlert) -> String {
        if alert.sentCount > 0, let lastSentAt = alert.lastSentAt {
            return "\(alert.sentCount) sent (last \(formatDate(lastSentAt)))"
        }
        return "\(alert.sentCount) sent"
    }

    static func cancelAccessibilityLabel(for alert: UrgentAlert) -> String {
        "Cancel urgent alert \(alert.id): \(alert.event)"
    }

    static func formatDate(_ date: Date) -> String {
        date.formatted(date: .abbreviated, time: .shortened)
    }
}
