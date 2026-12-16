import Foundation
import Observation

/// Keeps a document being edited saved, with no Save step, while the instance may write the same document meanwhile.
///
/// The editor hands over its text as it changes (`edited`); one save at a time sends the newest text with `base`, the
/// version that text was made from, and the server merges it into what the document holds now (three-way, §10.4), so
/// neither side's changes are lost. When the answer holds changes of the instance's, they are put into the editor
/// (`apply`) only while the operator is not typing (`current` still says what was sent); otherwise the text sent becomes
/// the base of the next save, which merges again. A newer version that arrives on its own (`remote`) is shown at once
/// when there is nothing unsaved, else merged the same way.
@MainActor
@Observable
public final class DocumentAutosaver {
    public enum Status: Equatable, Sendable {
        /// Nothing written yet in this editing session.
        case idle
        case saving
        /// All the operator's text is in the document. `merged`: the last save also brought the instance's changes.
        case saved(merged: Bool)
        /// The last save failed: it is tried again on the next change, or after `retryDelay`.
        case failed(String)
    }

    public private(set) var status: Status = .idle
    /// Places the last save found changed differently by both: the operator's text was kept there.
    public private(set) var conflicts = 0
    /// The instance's text the last conflicting save replaced with the operator's.
    public private(set) var dropped: [String] = []
    /// The sha of the version the server holds as far as this editor knows.
    public private(set) var sha: String
    /// The version the editor's text was made from: the merge's common ancestor.
    public private(set) var base: String
    /// What the server holds as far as this editor knows.
    public private(set) var saved: String
    /// The editor's newest text not yet confirmed saved (nil: none).
    public private(set) var pending: String?
    public var hasUnsaved: Bool { pending.map { $0 != saved } ?? false }

    public typealias Save = @MainActor (_ text: String, _ base: String) async throws -> DocAutosaveResponse
    /// Put this text into the editor (the instance's changes merged in).
    public var apply: (@MainActor (String) -> Void)?
    /// The editor's text right now (nil: it cannot say), to tell whether the operator typed since a save was sent.
    public var current: (@MainActor () async -> String?)?

    @ObservationIgnored private let save: Save
    @ObservationIgnored private var running: Task<Void, Never>?
    @ObservationIgnored private var known: Set<String>
    @ObservationIgnored private let retryDelay: Duration

    public init(text: String, sha: String, retryDelay: Duration = .seconds(3), save: @escaping Save) {
        self.base = text
        self.saved = text
        self.sha = sha
        self.known = [sha]
        self.retryDelay = retryDelay
        self.save = save
    }

    /// The editor's text changed: it is saved as soon as no other save is on its way.
    public func edited(_ text: String) {
        pending = text
        guard text != saved else { return }
        start()
    }

    /// Wait until everything handed over is saved (or a save failed).
    public func flush() async {
        if let text = await current?() { pending = text }
        if hasUnsaved { start() }
        await running?.value
    }

    /// The server's version as a poll read it. One this editor already knows (its own save, an older read) changes
    /// nothing; a new one (the instance wrote) is shown at once when the editor holds nothing unsaved, else merged.
    public func remote(text: String, sha: String) async {
        guard !known.contains(sha), running == nil else { return }
        let now = await current?() ?? pending ?? saved
        guard !known.contains(sha), running == nil else { return }
        known.insert(sha)
        if now == saved {
            adopt(text, sha: sha)
            apply?(text)
        } else {
            pending = now
            start()
        }
    }

    private func adopt(_ text: String, sha: String) {
        self.sha = sha
        known.insert(sha)
        base = text
        saved = text
        pending = nil
    }

    private func start() {
        guard running == nil else { return }
        running = Task { [weak self] in
            await self?.loop()
            self?.running = nil
        }
    }

    private func loop() async {
        while let text = pending, text != saved {
            status = .saving
            let answer: DocAutosaveResponse
            do {
                answer = try await save(text, base)
            } catch {
                let failure = APIError.from(error)
                status = .failed(failure?.message ?? error.localizedDescription)
                // A refusal (the document is gone, the path is refused) waits for the next change; the network is
                // tried again on its own.
                if let status = failure?.status, (400..<500).contains(status) { return }
                try? await Task.sleep(for: retryDelay)
                if Task.isCancelled { return }
                continue
            }
            sha = answer.sha
            known.insert(answer.sha)
            saved = answer.text
            conflicts = answer.conflicts
            dropped = answer.dropped
            let merged = answer.text != text
            if merged {
                // The instance's changes came back with it: shown only if the operator has not typed since.
                let now = await current?() ?? pending
                if now == text || now == nil {
                    base = answer.text
                    pending = nil
                    apply?(answer.text)
                } else {
                    base = text
                    pending = now
                }
            } else {
                base = text
                if pending == text { pending = nil }
            }
            status = .saved(merged: merged)
        }
    }
}
