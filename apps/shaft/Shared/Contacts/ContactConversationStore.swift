import Foundation
import Observation
import SHAFTKit

@MainActor
@Observable
final class ContactConversationStore {
    private let client: APIClient
    private let id: String
    private var etag: String?
    private var revision = 0
    private var older: [ContactMessage] = []
    private(set) var answer: ContactMessagesResponse?
    private(set) var hasEarlier = false
    private(set) var refreshing = false
    private(set) var busy = false
    private(set) var messagesRead = ReadState()
    private var failedRead: (earlier: Bool, force: Bool)?

    func retry() async {
        guard let failedRead else { return }
        await refresh(earlier: failedRead.earlier, force: failedRead.force)
    }

    init(client: APIClient, id: String) {
        self.client = client
        self.id = id
    }

    var hasLoadedEarlier: Bool { !older.isEmpty }

    var messages: [ContactMessage] { older + (answer?.messages ?? []) }

    @discardableResult
    func refresh(earlier: Bool = false, force: Bool = false) async -> Bool {
        guard !busy, force || !refreshing else { return false }
        revision += 1
        let revision = self.revision
        refreshing = true
        defer { if revision == self.revision { refreshing = false } }
        do {
            let recent = try await client.contactMessages(id, etag: force ? nil : etag)
            var answer = self.answer
            var etag = self.etag
            if case let .value(value, tag) = recent {
                answer = value
                etag = tag
            }
            guard let answer else { return false }

            // Refresh the pages the operator already opened, using cursors from the current server order.
            let oldest = older.first?.id
            var history: [ContactMessage] = []
            var page = answer
            // A reply waiting for approval can be on a newer page than the message it answers.
            var missingParents = Set(page.messages.compactMap(\.waitingReplyParent))
            missingParents.subtract(page.messages.map(\.id))
            var moreForOperator = earlier
            var reachedOldest = oldest == nil || page.messages.contains { $0.id == oldest }
            while page.more, let before = page.messages.first?.id,
                  !reachedOldest || moreForOperator || !missingParents.isEmpty {
                if reachedOldest { moreForOperator = false }
                guard revision == self.revision, !Task.isCancelled,
                      case let .value(previous, _) = try await client.contactMessages(id, before: before),
                      !previous.messages.isEmpty else { break }
                history.insert(contentsOf: previous.messages, at: 0)
                missingParents.formUnion(previous.messages.compactMap(\.waitingReplyParent))
                missingParents.subtract(previous.messages.map(\.id))
                reachedOldest = previous.messages.contains { $0.id == oldest }
                page = previous
            }
            guard revision == self.revision, !Task.isCancelled else { return false }
            self.answer = answer
            self.etag = etag
            older = history
            hasEarlier = page.more
            // Polling the recent messages cannot resolve a failed request for more history.
            if earlier || failedRead?.earlier != true {
                messagesRead.succeed()
                failedRead = nil
            }
            return true
        } catch {
            guard revision == self.revision, !Task.isCancelled, let failure = APIError.from(error) else { return false }
            // Nor does its failure take the place of theirs: Try Again still asks for the history.
            guard earlier || failedRead?.earlier != true else { return false }
            messagesRead.fail(failure)
            failedRead = (earlier, force)
            return false
        }
    }

    func apply(_ action: (APIClient) async throws -> ContactMessagesResponse) async throws {
        busy = true
        revision += 1
        refreshing = false
        etag = nil
        defer { busy = false }
        let answer = try await action(client)
        if hasLoadedEarlier {
            let latestIDs = Set(answer.messages.map(\.id))
            older = messages.filter { !latestIDs.contains($0.id) }
        } else {
            hasEarlier = answer.more
        }
        self.answer = answer
        if failedRead?.earlier != true {
            messagesRead.succeed()
            failedRead = nil
        }
    }
}

extension ContactMessage {
    var isWaitingForApproval: Bool {
        state == .waiting && (from == .instance || from == .reader)
    }

    var waitingReplyParent: String? { isWaitingForApproval ? replyTo : nil }
}
