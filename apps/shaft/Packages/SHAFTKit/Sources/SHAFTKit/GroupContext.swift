import Foundation
import Observation

public struct GroupContextSummary: Codable, Sendable, Hashable {
    public var instructions: Bool
    public var sources: Int
    public var unavailable: Int
    public var decisions: Int
    public var people: Int?
    public var questions: Int?
    public var proposals: Int?
}

public struct GroupContext: Codable, Sendable, Equatable {
    public struct Source: Codable, Sendable, Equatable, Identifiable {
        public var id: String
        public var kind: String
        public var ref: String
        public var title: String
        public var added: Date?
        public var available: Bool
        public var why: String?
    }

    public struct Decision: Codable, Sendable, Equatable, Identifiable {
        public var id: String
        public var text: String
        public var confirmed: Date?
        public var from: Origin?
        public var answers: String?
    }

    public struct Person: Codable, Sendable, Equatable, Identifiable {
        public var id: String
        public var name: String
        public var note: String
        public var added: Date?
        public var from: Origin?
    }

    public struct Question: Codable, Sendable, Equatable, Identifiable {
        public var id: String
        public var text: String
        public var asked: Date?
        public var from: Origin?
    }

    public struct ReplacedDecision: Codable, Sendable, Equatable, Identifiable {
        public var id: String
        public var text: String
        public var confirmed: Date?
        public var from: Origin?
        public var answers: String?
        public var replaced: Date?
        public var by: String
    }

    public struct Proposal: Codable, Sendable, Equatable, Identifiable {
        public var id: String
        public var kind: String
        public var text: String
        public var name: String
        public var about: String?
        public var proposed: Date?
        public var from: Origin?
    }

    public struct Origin: Codable, Sendable, Equatable {
        public var cid: String
        public var title: String
    }

    public var group: CustomThreadGroup
    public var rev: Int
    public var instructions: String
    public var sources: [Source]
    public var decisions: [Decision]
    public var people: [Person]?
    public var questions: [Question]?
    public var replaced: [ReplacedDecision]?
    public var proposals: [Proposal]?
}

@MainActor @Observable
public final class GroupContextStore {
    private let client: APIClient
    private let instance: String
    private let group: String
    private var loading = false
    public private(set) var content: GroupContext?
    public private(set) var error: APIError?
    public private(set) var saving = false

    public init(client: APIClient, instance: String, group: String) {
        self.client = client
        self.instance = instance
        self.group = group
    }

    public func load() async {
        guard await begin(saving: false) else { return }
        defer { loading = false }
        do {
            content = try await client.groupContext(instance, group: group)
            error = nil
        } catch {
            if let failure = APIError.from(error) { self.error = failure }
        }
    }

    public func setInstructions(_ text: String) async -> Bool {
        await change {
            // The revision is read after the preceding local change has finished.
            let previous: GroupContext
            if let content { previous = content }
            else {
                previous = try await client.groupContext(instance, group: group)
                content = previous
            }
            return try await client.setGroupInstructions(instance, group: group, text: text, rev: previous.rev)
        }
    }

    public func addSource(kind: String, ref: String, title: String = "") async -> Bool {
        await change { try await client.addGroupSource(instance, group: group, kind: kind, ref: ref, title: title) }
    }

    public func addFile(name: String, data: Data, type: String) async -> Bool {
        await change { try await client.addGroupFile(instance, group: group, name: name, data: data, type: type) }
    }

    public func removeSource(_ id: String) async -> Bool {
        await change { try await client.removeGroupSource(instance, group: group, id: id) }
    }

    public func addDecision(_ text: String, cid: String? = nil, about: String? = nil) async -> Bool {
        await change { try await client.addGroupDecision(instance, group: group, text: text, cid: cid, about: about) }
    }

    public func editDecision(_ id: String, _ text: String) async -> Bool {
        await change { try await client.editGroupDecision(instance, group: group, id: id, text: text) }
    }

    public func removeDecision(_ id: String) async -> Bool {
        await change { try await client.removeGroupDecision(instance, group: group, id: id) }
    }

    public func addPerson(name: String, note: String = "", cid: String? = nil) async -> Bool {
        await change { try await client.addGroupPerson(instance, group: group, name: name, note: note, cid: cid) }
    }

    public func editPerson(_ id: String, name: String, note: String = "") async -> Bool {
        await change { try await client.editGroupPerson(instance, group: group, id: id, name: name, note: note) }
    }

    public func removePerson(_ id: String) async -> Bool {
        await change { try await client.removeGroupPerson(instance, group: group, id: id) }
    }

    public func addQuestion(_ text: String, cid: String? = nil) async -> Bool {
        await change {
            let answer = try await client.addGroupQuestion(instance, group: group, text: text, cid: cid)
            // A server from before open questions answers 200 and saves nothing.
            guard answer.questions != nil else {
                throw APIError.server(status: 409, error: ServerError(
                    code: "refused", message: "The server does not keep open questions yet. Update it, then try again."))
            }
            return answer
        }
    }

    public func editQuestion(_ id: String, _ text: String) async -> Bool {
        await change { try await client.editGroupQuestion(instance, group: group, id: id, text: text) }
    }

    public func removeQuestion(_ id: String) async -> Bool {
        await change { try await client.removeGroupQuestion(instance, group: group, id: id) }
    }

    public func removeReplaced(_ id: String) async -> Bool {
        await change { try await client.removeGroupReplaced(instance, group: group, id: id) }
    }

    public func acceptProposal(_ id: String, text: String? = nil, name: String? = nil) async -> Bool {
        await change { try await client.acceptGroupProposal(instance, group: group, id: id, text: text, name: name) }
    }

    public func dismissProposal(_ id: String) async -> Bool {
        await change { try await client.dismissGroupProposal(instance, group: group, id: id) }
    }

    private func begin(saving change: Bool) async -> Bool {
        while saving || loading {
            guard (try? await Task.sleep(for: .milliseconds(50))) != nil else { return false }
        }
        guard !Task.isCancelled else { return false }
        if change { saving = true } else { loading = true }
        return true
    }

    private func change(_ request: () async throws -> GroupContext) async -> Bool {
        guard await begin(saving: true) else { return false }
        defer { saving = false }
        do {
            content = try await request()
            error = nil
            return true
        } catch {
            if let failure = APIError.from(error) {
                self.error = failure
                if failure.status == 409, failure.code == "stale" {
                    // Keep the refusal visible. The caller still owns the edited text.
                    if let fresh = try? await client.groupContext(instance, group: group) { content = fresh }
                }
            }
            return false
        }
    }
}
