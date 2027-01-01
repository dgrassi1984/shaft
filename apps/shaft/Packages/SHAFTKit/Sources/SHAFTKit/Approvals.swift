import Foundation
import Observation
import UserNotifications

/// A calendar change submitted for the operator's approval.
public struct Approval: Codable, Sendable, Equatable, Identifiable {
    public enum State: String, Codable, Sendable {
        case pending, approved, declined, expired, failed
    }

    public enum Decision: String, Sendable {
        case approve, decline, overreach
    }

    public let id: String
    public let instance: String
    public let state: State
    /// create, move or respond; a string, so a kind added by a newer server does not hide the whole list.
    public let action: String
    public let headline: String
    public let title: String
    public let when: String
    public let wasWhen: String?
    public let changes: [String]
    public let calendar: String
    public let notified: [String]
    public let warnings: [String]
    public let canOverreach: Bool
    public let createdAt: Date
    public let expiresAt: Date
    public let decidedAt: Date?
    public let result: String

    var failureReason: String? {
        guard state == .failed else { return nil }
        return result.isEmpty ? "The calendar change could not be submitted." : result
    }
}

public struct ApprovalsResponse: Codable, Sendable, Equatable {
    public let approvals: [Approval]
    public let pending: Int
}

struct ApprovalResponse: Codable, Sendable {
    let approval: Approval
}

/// The approval counts `GET /app/v1/instances` carries: the sidebar's badge and the strip in the instance's chat.
public struct ApprovalCounts: Codable, Sendable, Equatable {
    public let pending: Int
    public let byInstance: [String: Int]
}

@MainActor
@Observable
public final class ApprovalsStore {
    public private(set) var approvals: [Approval] = []
    public private(set) var loaded = false
    public private(set) var working: Set<String> = []
    public private(set) var listRead = ReadState()
    public var refreshError: String? { listRead.failure }
    public private(set) var actionError: String?
    @ObservationIgnored private let client: APIClient
    @ObservationIgnored private var etag: String?
    @ObservationIgnored private var generation = 0

    public init(client: APIClient) {
        self.client = client
    }

    public var pending: [Approval] { approvals.filter { $0.state == .pending } }
    public var recent: [Approval] { approvals.filter { $0.state != .pending } }

    public func refresh() async {
        await client.restoreCached("/app/v1/approvals", as: ApprovalsResponse.self,
                                   if: { !loaded && generation == 0 }) { value, tag in
            approvals = value.approvals
            etag = tag
            loaded = true
        }
        guard !Task.isCancelled else { return }
        generation += 1
        let request = generation
        do {
            let response = try await client.approvals(etag: etag)
            guard request == generation, !Task.isCancelled else { return }
            if case .value(let answer, let etag) = response {
                approvals = answer.approvals
                self.etag = etag
            }
            loaded = true
            listRead.succeed()
        } catch {
            guard request == generation, !Task.isCancelled else { return }
            listRead.fail(error)
        }
    }

    @discardableResult
    public func act(_ approval: Approval, _ decision: Approval.Decision) async -> Bool {
        guard working.insert(approval.id).inserted else { return false }
        defer { working.remove(approval.id) }
        actionError = nil
        do {
            let changed = try await client.approval(approval.id, decision)
            // A list read started before the decision may still show this row as pending.
            generation += 1
            etag = nil
            approvals.removeAll { $0.id == changed.id }
            let index = approvals.firstIndex {
                $0.state != .pending && ($0.decidedAt ?? $0.createdAt) <= (changed.decidedAt ?? changed.createdAt)
            }
            approvals.insert(changed, at: index ?? approvals.endIndex)
            actionError = changed.failureReason
            return actionError == nil
        } catch {
            etag = nil
            await refresh()
            // Later polls can clear load errors while the decision's refusal stays visible.
            actionError = APIError.from(error)?.message
            return false
        }
    }
}

/// An approval's notification: Approve and Decline, each asking a locked device to unlock first, because approving
/// sends something to other people.
public enum ApprovalNotification {
    public static let category = "shaft.approval"

    /// The system cuts a longer body without saying where: its Approve is in the app, on the card that shows all of it.
    static func showsWhole(_ body: String) -> Bool {
        body.count <= 300 && body.split(whereSeparator: \.isNewline).count <= 8
    }

    private static let actions: [(id: String, title: String, decision: Approval.Decision)] = [
        ("approval.approve", "Approve", .approve),
        ("approval.decline", "Decline", .decline),
    ]

    static var notificationCategory: UNNotificationCategory {
        UNNotificationCategory(identifier: category, actions: actions.map {
            UNNotificationAction(identifier: $0.id, title: $0.title, options: [.authenticationRequired])
        }, intentIdentifiers: [], options: NotificationContent.carPlayCategoryOptions)
    }

    public static func action(_ identifier: String) -> Approval.Decision? {
        actions.first { $0.id == identifier }?.decision
    }

    public static func install() async {
        await QuestionCategoryRegistry.shared.ensureFixedCategories()
    }
}
