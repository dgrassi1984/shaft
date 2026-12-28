import Foundation
import Observation

public struct ChoiceOption: Codable, Sendable, Equatable {
    public var label: String
    public var detail: String?
}

public struct Choices: Codable, Sendable, Equatable {
    public var options: [ChoiceOption]
    public var multiple: Bool
}

public struct ChoiceAnswer: Codable, Sendable, Equatable {
    public var picked: [Int]
    public var other: String?
    public var ts: Date
    public var text: String? = nil

    public func summary(in choices: Choices) -> String {
        var parts = picked.compactMap { choices.options.indices.contains($0) ? choices.options[$0].label : nil }
        if let other, !other.isEmpty { parts.append("Other: \(other)") }
        return parts.joined(separator: "; ")
    }
}

public struct MailEdit: Codable, Sendable, Equatable {
    public var version: String
    public var to: String
    public var cc: String
    public var bcc: String
    public var subject: String
    public var text: String

    public init(from draft: MailDraft) {
        version = draft.version
        to = draft.to
        cc = draft.cc
        bcc = draft.bcc
        subject = draft.subject
        text = draft.text
    }
}

public struct ChoiceAnswerRequest: Codable, Sendable, Equatable {
    public let cid: String
    public let file: String
    public let picked: [Int]
    public let other: String?
    public let mid: String
    public let text: String?
    public let mail: MailEdit?
    public var surface: MessageSurface? = nil

    public init(cid: String, file: String, picked: [Int], other: String?, text: String? = nil, mail: MailEdit? = nil,
                mid: String = OutgoingMessage.newMid()) {
        self.cid = cid
        self.file = file
        self.picked = picked.sorted()
        self.other = other
        self.mid = mid
        self.text = text
        self.mail = mail
    }
}

public struct ChoiceAnswerResponse: Codable, Sendable, Equatable {
    public var said: String
    public var answer: ChoiceAnswer
}

/// Ordinary submissions freeze their request for Retry. Message drafts can be edited and sent again after a failure.
@MainActor
@Observable
public final class QuestionAnswers {
    public struct Pending: Sendable, Equatable {
        public let request: ChoiceAnswerRequest
        public var sending: Bool
        public var error: APIError?
        public var answer: ChoiceAnswer?
        public internal(set) var said: String?
        var isDraft = false
    }

    public private(set) var pending: [String: Pending] = [:]
    public var edits: [String: String] = [:]
    public var mailEdits: [String: MailEdit] = [:]

    public init() {}

    nonisolated public static func valid(picked: [Int], other: String, choices: Choices) -> Bool {
        (!picked.isEmpty || !other.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            && (choices.multiple || picked.count <= 1)
            && picked.allSatisfy { choices.options.indices.contains($0) }
            && other.count <= 2000
    }

    nonisolated public static func validDraft(text: String, max: Int) -> Bool {
        !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && text.unicodeScalars.count <= max
    }

    nonisolated public static func validMail(_ edit: MailEdit, max: Int) -> Bool {
        [edit.to, edit.cc, edit.bcc].contains { !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
            && edit.text.unicodeScalars.count <= max
    }

    public enum MailConflict: Equatable, Sendable {
        case none, conflict
    }

    nonisolated public static func mailConflict(_ edit: MailEdit?, draft: MailDraft) -> MailConflict {
        guard var edit, edit.version != draft.version else { return .none }
        edit.version = draft.version
        return edit == MailEdit(from: draft) ? .none : .conflict
    }

    func reconcileMail(file: String, draft: MailDraft) {
        guard let edit = mailEdits[file] else { return }
        if draft.state != "pending" || (edit.version != draft.version && Self.mailConflict(edit, draft: draft) == .none) {
            useGmailVersion(file: file)
        }
    }

    public func useGmailVersion(file: String) {
        mailEdits.removeValue(forKey: file)
    }

    public func keepMine(file: String, draft: MailDraft) {
        mailEdits[file]?.version = draft.version
    }

    public func send(file: String, cid: String, picked: [Int], other: String?,
                     text: String? = nil, mail: MailEdit? = nil, isDraft: Bool = false, instance: String, client: APIClient) async {
        let draft = isDraft || text != nil || mail != nil
        if let entry = pending[file] {
            guard draft, entry.isDraft, !entry.sending, entry.answer == nil else { return }
        }
        let body = ChoiceAnswerRequest(cid: cid, file: file, picked: picked, other: other, text: text, mail: mail)
        pending[file] = Pending(request: body, sending: true, isDraft: draft)
        await attempt(file: file, instance: instance, client: client)
    }

    func receiveAnswer(file: String, answer: ChoiceAnswer) {
        if let entry = pending[file], entry.answer != answer {
            pending[file]?.answer = answer
        }
        if edits[file] != nil { edits.removeValue(forKey: file) }
        if mailEdits[file] != nil { mailEdits.removeValue(forKey: file) }
    }

    public func retry(file: String, instance: String, client: APIClient) async {
        guard let entry = pending[file], !entry.sending, entry.answer == nil else { return }
        pending[file]?.sending = true
        pending[file]?.error = nil
        await attempt(file: file, instance: instance, client: client)
    }

    private func attempt(file: String, instance: String, client: APIClient) async {
        guard let entry = pending[file] else { return }
        do {
            let response = try await client.answer(instance, entry.request)
            pending[file]?.said = response.said
            receiveAnswer(file: file, answer: response.answer)
        } catch {
            // An ambiguous cancellation can have reached the server, so preserve the request for manual Retry too.
            let failure = APIError.from(error) ?? .transport(code: NSURLErrorCancelled, message: "The answer send was interrupted.")
            pending[file]?.error = failure
            if case .server(409, let body) = failure, body.code == "answered", let answer = body.answer {
                receiveAnswer(file: file, answer: answer)
            }
        }
        pending[file]?.sending = false
    }
}

public extension FeedRows {
    /// Only the feed being shown counts; timestamps choose the oldest even if items arrive out of order.
    static func waitingQuestions(_ feed: Feed) -> [SentItem] {
        (feed.content?.items ?? []).compactMap { item in
            guard case .sent(let question) = item, question.kind == "question", question.open else { return nil }
            return question
        }.sorted { $0.ts < $1.ts }
    }
}
