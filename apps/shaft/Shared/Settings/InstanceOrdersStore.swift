import Foundation
import Observation
import SHAFTKit

/// An instance's standing orders (`GET|POST /app/v1/orders/<instance>`, `POST /app/v1/orders/<instance>/drop`).
@MainActor
@Observable
final class InstanceOrdersStore {
    struct ActionError: Equatable {
        let id: String
        let message: String
    }

    static let newerServerMessage = "This needs a newer SHAFT server."

    let instance: String
    private(set) var orders: [StandingOrder]?
    private(set) var dropped: [StandingOrder] = []
    private(set) var maxText = 1000
    private(set) var maxOrders = 40
    private(set) var loading = false
    private(set) var loadError: String?
    private(set) var unsupported = false

    var draft = ""
    private(set) var adding = false
    private(set) var dropping: String?
    private(set) var restoring: String?
    private(set) var addError: String?
    private(set) var dropError: ActionError?
    private(set) var restoreError: ActionError?

    @ObservationIgnored private let client: APIClient
    @ObservationIgnored private var loadGeneration = 0
    @ObservationIgnored private var refreshPending = false

    init(client: APIClient, instance: String) {
        self.client = client
        self.instance = instance
    }

    var busy: Bool {
        adding || dropping != nil || restoring != nil
    }

    var trimmedDraft: String {
        draft.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    var draftLength: Int {
        trimmedDraft.unicodeScalars.count
    }

    var isDraftTooLong: Bool {
        draftLength > maxText
    }

    var canAdd: Bool {
        !busy && orders != nil && !trimmedDraft.isEmpty && !isDraftTooLong
    }

    var unlistedDropError: ActionError? {
        guard let dropError, orders?.contains(where: { $0.id == dropError.id }) != true else { return nil }
        return dropError
    }

    var unlistedRestoreError: ActionError? {
        guard let restoreError, !dropped.contains(where: { $0.id == restoreError.id }) else { return nil }
        return restoreError
    }

    func draftDidChange() {
        addError = nil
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
            let answer = try await client.orders(instance)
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
    func add() async -> Bool {
        guard canAdd else { return false }
        let text = trimmedDraft
        adding = true
        addError = nil
        let succeeded: Bool
        do {
            let answer = try await client.addOrder(instance, text: text)
            show(answer)
            draft = ""
            succeeded = true
        } catch {
            succeeded = false
            if !APIError.isCancellation(error) {
                let failure = APIError.from(error)
                if failure?.status == 404 {
                    addError = Self.newerServerMessage
                } else {
                    addError = failure?.message ?? error.localizedDescription
                }
            }
        }
        adding = false
        await drainPendingRefresh()
        return succeeded
    }

    @discardableResult
    func drop(id: String) async -> Bool {
        guard !busy else { return false }
        dropping = id
        dropError = nil
        let succeeded: Bool
        do {
            let answer = try await client.dropOrder(instance, id: id)
            show(answer)
            succeeded = true
        } catch {
            succeeded = false
            if !APIError.isCancellation(error) {
                let failure = APIError.from(error)
                if failure?.status == 404 || failure?.status == 409 {
                    refreshPending = false
                    await performLoad()
                    if orders?.contains(where: { $0.id == id }) == true {
                        dropError = ActionError(id: id, message: failure?.message ?? error.localizedDescription)
                    }
                } else {
                    dropError = ActionError(id: id, message: failure?.message ?? error.localizedDescription)
                }
            }
        }
        dropping = nil
        await drainPendingRefresh()
        return succeeded
    }

    @discardableResult
    func restore(_ order: StandingOrder) async -> Bool {
        guard !busy else { return false }
        restoring = order.id
        restoreError = nil
        let succeeded: Bool
        do {
            let answer = try await client.addOrder(instance, text: order.text)
            show(answer)
            succeeded = true
        } catch {
            succeeded = false
            if !APIError.isCancellation(error) {
                let failure = APIError.from(error)
                let message = failure?.status == 404
                    ? Self.newerServerMessage
                    : (failure?.message ?? error.localizedDescription)
                restoreError = ActionError(id: order.id, message: message)
            }
        }
        restoring = nil
        await drainPendingRefresh()
        return succeeded
    }

    /// The list a change answered with: newer than any load still on its way, which is dropped.
    private func show(_ answer: StandingOrders) {
        loadGeneration += 1
        loading = false
        apply(answer)
    }

    private func apply(_ answer: StandingOrders) {
        orders = Array(answer.orders.reversed())
        dropped = answer.dropped
        maxText = answer.maxText
        maxOrders = answer.maxOrders
        loadError = nil
        unsupported = false
    }

    func activeMetadata(for order: StandingOrder) -> String {
        var parts = [order.id]
        if let addedAt = order.addedAt {
            parts.append(Self.formatDate(addedAt))
        }
        if order.by == "instance" {
            parts.append("recorded by \(instance) from what you said")
        } else {
            parts.append("yours")
        }
        if order.refusals > 0 {
            parts.append("stopped \(order.refusals) \(order.refusals == 1 ? "message or action" : "messages or actions")")
        }
        return parts.joined(separator: " · ")
    }

    func droppedMetadata(for order: StandingOrder) -> String {
        var parts = [order.id]
        if let droppedAt = order.droppedAt {
            parts.append(Self.formatDate(droppedAt))
        }
        if order.droppedBy == "instance" {
            let asked = order.asked.trimmingCharacters(in: .whitespacesAndNewlines)
            if asked.isEmpty {
                parts.append("dropped by \(instance)")
            } else {
                parts.append("dropped by \(instance) because you asked: \u{201C}\(asked)\u{201D}")
            }
        } else {
            parts.append("dropped by you")
        }
        if let replacement = order.replacedBy, !replacement.isEmpty {
            parts.append("replaced by \(replacement)")
        }
        return parts.joined(separator: " · ")
    }

    static func dropAccessibilityLabel(for order: StandingOrder) -> String {
        "Drop order \(order.id): \(order.text)"
    }

    static func restoreAccessibilityLabel(for order: StandingOrder) -> String {
        "Restore order \(order.id): \(order.text)"
    }

    static func formatDate(_ date: Date) -> String {
        date.formatted(date: .abbreviated, time: .shortened)
    }
}
