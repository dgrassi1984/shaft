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

    /// This edit, read when Send was pressed, with the message as `current` has it once dictation's last words are in.
    /// The addresses and the subject are never dictated: a change there after Send is the system's.
    public func finished(by current: MailEdit) -> MailEdit {
        var edit = self
        edit.text = current.text
        return edit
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
    /// Given while the operator talks with the instance: what it replies is heard. Sent only when true.
    public var voice: Bool? = nil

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
    /// The `mid` of the answer that was taken: not this request's when another device's came first.
    public var mid: String? = nil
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
        /// Another device's answer came first: this one started nothing.
        var elsewhere = false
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
        let separators = CharacterSet.whitespacesAndNewlines.union(CharacterSet(charactersIn: ",;"))
        return [edit.to, edit.cc, edit.bcc].contains { !$0.trimmingCharacters(in: separators).isEmpty }
            && edit.text.unicodeScalars.count <= max
    }

    // Keep these patterns in step with supervisor/mail.py's parse_addresses.
    nonisolated private static let addressPieces = try! NSRegularExpression(
        pattern: #"(?:"(?:[^"\\]|\\[^\n])*"|<[^>]*>|[^,;\n])+"#)
    nonisolated private static let namedAddress = try! NSRegularExpression(
        pattern: #"\A(?:"((?:[^"\\]|\\[^\n])*)"|([^<>"]*))[\s\x1c-\x1f]*<([^<>]*)>\z"#)
    nonisolated private static let addressPattern = #"\A[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+\z"#
    nonisolated private static let mailWhitespace = CharacterSet(charactersIn:
        "\t\n\u{b}\u{c}\r\u{1c}\u{1d}\u{1e}\u{1f} \u{85}\u{a0}\u{1680}"
        + "\u{2000}\u{2001}\u{2002}\u{2003}\u{2004}\u{2005}\u{2006}\u{2007}\u{2008}\u{2009}\u{200a}"
        + "\u{2028}\u{2029}\u{202f}\u{205f}\u{3000}")

    nonisolated public static func invalidMailAddress(_ line: String) -> String? {
        let source = line as NSString
        let range = NSRange(location: 0, length: source.length)
        for part in addressPieces.matches(in: line, range: range) {
            let piece = source.substring(with: part.range).trimmingCharacters(in: mailWhitespace)
            if piece.isEmpty { continue }
            let raw = piece as NSString
            var address = piece
            if let match = namedAddress.firstMatch(in: piece, range: NSRange(location: 0, length: raw.length)) {
                let name = raw.substring(with: match.range(at: match.range(at: 1).location == NSNotFound ? 2 : 1))
                if name.unicodeScalars.contains(where: { $0.value < 32 || $0.value == 127 }) { return piece }
                address = raw.substring(with: match.range(at: 3)).trimmingCharacters(in: mailWhitespace)
            }
            guard address.range(of: addressPattern, options: .regularExpression) != nil else { return piece }
            // Python's Address also requires a dot-atom local part.
            let local = address.prefix { $0 != "@" }
            if local.first == "." || local.last == "." || local.contains("..") { return piece }
        }
        return nil
    }

    nonisolated public static func mailAddressErrors(_ edit: MailEdit, draft: MailDraft) -> [WritableKeyPath<MailEdit, String>: String] {
        let original = MailEdit(from: draft)
        let keys: [WritableKeyPath<MailEdit, String>] = [\.to, \.cc, \.bcc]
        var errors: [WritableKeyPath<MailEdit, String>: String] = [:]
        for key in keys where edit[keyPath: key] != original[keyPath: key] {
            errors[key] = invalidMailAddress(edit[keyPath: key])
        }
        return errors
    }

    /// A list of addresses after Return: ready for the next one, with a single separator at its end.
    nonisolated public static func endingAddress(_ list: String) -> String {
        let trimmed = list.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let last = trimmed.last, !",;".contains(last) else { return list }
        return trimmed + ", "
    }

    nonisolated public static func mailSubjectsMatch(_ subject: String, _ original: String) -> Bool {
        func normalized(_ value: String) -> String {
            value.split(whereSeparator: \.isWhitespace).joined(separator: " ").lowercased()
                .replacingOccurrences(of: #"^(?:(?:re|fwd|fw) *: *)+"#, with: "", options: .regularExpression)
        }
        return normalized(subject) == normalized(original)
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
                     text: String? = nil, mail: MailEdit? = nil, isDraft: Bool = false, voice: Bool = false, instance: String,
                     client: APIClient) async {
        let draft = isDraft || text != nil || mail != nil
        if let entry = pending[file] {
            guard draft, entry.isDraft, !entry.sending, entry.answer == nil else { return }
        }
        var body = ChoiceAnswerRequest(cid: cid, file: file, picked: picked, other: other, text: text, mail: mail)
        if voice { body.voice = true }
        pending[file] = Pending(request: body, sending: true, isDraft: draft)
        await attempt(file: file, instance: instance, client: client)
    }

    /// Record an answer returned by another endpoint (such as `/marked` for a file-request card), so the card shows
    /// its settled state at once without waiting for the next feed poll.
    public func recordAnswer(file: String, cid: String, mid: String, said: String, answer: ChoiceAnswer?) {
        let request = ChoiceAnswerRequest(cid: cid, file: file, picked: answer?.picked ?? [0],
                                          other: answer?.other, mid: mid)
        pending[file] = Pending(request: request, sending: false, error: nil, answer: answer, said: said, isDraft: true)
        if edits[file] != nil { edits.removeValue(forKey: file) }
        if mailEdits[file] != nil { mailEdits.removeValue(forKey: file) }
    }

    func forget(file: String) {
        guard pending[file]?.sending == false else { return }
        pending.removeValue(forKey: file)
    }

    /// The message `mid` that answered a card was cancelled: the card waits again.
    func forget(mid: String) {
        for (file, entry) in pending where entry.request.mid == mid { forget(file: file) }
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
            pending[file]?.elsewhere = response.mid.map { $0 != entry.request.mid } ?? false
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

public extension SentItem {
    /// A question answered by picking: an approval ("Do it", "Don't") or any other choice. A draft, a document change
    /// and a request for a file have cards of their own.
    var isPlainQuestion: Bool {
        kind == "question" && choices != nil && draft == nil && mailDraft == nil && docEdit == nil && fileRequest == nil
    }
}

public extension QuestionAnswers {
    /// Every question of the feed answered by a tap, by file: whether its answer has started a reply to follow. A file it
    /// asked for is not here: Talk sends that itself.
    func replying(in feed: Feed?, main: Bool) -> [String: Bool] {
        (feed?.content?.items ?? []).reduce(into: [:]) { found, item in
            guard case .sent(let question) = item, question.kind == "question", question.choices != nil,
                  question.fileRequest == nil, let file = question.file else { return }
            let entry = pending[file]
            found[file] = (question.answer != nil || entry?.answer != nil) && Self.startsReply(entry, main: main)
        }
    }

    /// Whether an answered card has started a reply. Given from here in Talk, its request says so when it returns: the
    /// feed can show the card answered before the reply exists, and following then would find the one before it. With that
    /// word lost on the way, the feed's is taken. An answer that came too late started none. In Main another device's
    /// answer starts none either: it waits for the next cycle.
    nonisolated static func startsReply(_ entry: Pending?, main: Bool) -> Bool {
        guard let entry, entry.request.voice == true else { return !main }
        guard !entry.sending else { return false }
        if case .server = entry.error { return false }              // refused, or another device's answer came first
        return !entry.elsewhere
    }

    /// The questions still open among those asked since `since`, oldest first.
    func open(in feed: Feed?, since: Date, except hidden: Set<String>) -> [SentItem] {
        guard let feed else { return [] }
        return FeedRows.waitingQuestions(feed).filter { question in
            guard question.isPlainQuestion, question.ts >= since, question.answer == nil, let file = question.file
            else { return false }
            return !hidden.contains(file) && pending[file]?.answer == nil
        }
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
