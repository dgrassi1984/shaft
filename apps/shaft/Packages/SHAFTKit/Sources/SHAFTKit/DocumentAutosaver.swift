import Foundation
import Observation

/// Keeps a document being edited saved, with no Save step, while the instance may write the same document meanwhile.
///
/// The editor hands over its text as it changes (`edited`); one save at a time sends the newest text with `base`, the
/// version that text was made from, and the server merges it into what the document holds now (three-way, §10.4), so
/// neither side's changes are lost. When the answer holds changes of the instance's, they are put into the editor
/// (`apply`) only while the operator is not typing: the editor itself refuses them when it no longer holds the text sent,
/// which then becomes the base of the next save, and that merges again. `base` moves to a merged text only once the
/// editor shows it: before, a save would take the instance's changes back out. A newer version that arrives on its own
/// (`remote`) is shown at once when there is nothing unsaved, else merged the same way.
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
    /// Places the saves found changed differently by both: the operator's text was kept there.
    public private(set) var conflicts = 0
    /// The instance's text they replaced with the operator's.
    public private(set) var dropped: [String] = []
    /// The sha of the version the server holds as far as this editor knows.
    public private(set) var sha: String
    /// The version the editor's text was made from: the merge's common ancestor.
    public private(set) var base: String
    /// What the server holds as far as this editor knows.
    public private(set) var saved: String
    /// The editor's newest text not yet confirmed saved (nil: none).
    public private(set) var pending: String?
    /// Also with a save that got no answer: until it is settled, what the server holds is not known.
    public var hasUnsaved: Bool { unanswered != nil || typed != nil }
    private var typed: String? { pending == saved ? nil : pending }

    /// `id`: the save's own, the same when it is sent again.
    public typealias Save = @MainActor (_ text: String, _ base: String, _ id: String) async throws -> DocAutosaveResponse
    /// Put this text into the editor (the instance's changes merged in) if it still holds `read`, checked in one step with
    /// the change. False: it was typed over since, and is as it was.
    public var apply: (@MainActor (_ text: String, _ read: String) async -> Bool)?
    /// The editor's text right now (nil: it cannot say), to tell whether the operator typed since a save was sent.
    public var current: (@MainActor () async -> String?)?

    @ObservationIgnored private let save: Save
    @ObservationIgnored private var running: Task<Void, Never>?
    /// Every version seen here. One that comes again is an old read, or the same text put back.
    @ObservationIgnored private var known: Set<String>
    /// The last version told (`remote`) that is taken in.
    @ObservationIgnored private var settled: String
    /// The text of a save with no answer: it may be in, and what was typed since, told from the old base, would then bring
    /// its words in twice. Sent again as it was; with something else to save by then, the server is first asked whether it
    /// is in (its id, with nothing changed), and one that is not no longer counts. `asked`: it was, and only the answer
    /// settles it, whatever is typed meanwhile.
    @ObservationIgnored private var unanswered: (text: String, id: String, asked: Bool)?
    @ObservationIgnored private var dropping = false
    /// A newer version is being put into the editor, and the one that came meanwhile.
    @ObservationIgnored private var showing = false
    @ObservationIgnored private var next: (text: String, sha: String)?
    /// A version read while the saver was at work. Which of the two is newer cannot be told from here (it may have been
    /// read before our save went in), so its text is not shown: the server is asked again.
    @ObservationIgnored private var missed: String?
    @ObservationIgnored private let retryDelay: Duration

    public init(text: String, sha: String, retryDelay: Duration = .seconds(3), save: @escaping Save) {
        self.base = text
        self.saved = text
        self.sha = sha
        self.known = [sha]
        self.settled = sha
        self.retryDelay = retryDelay
        self.save = save
    }

    /// Something is on its way to the server or into the editor.
    public var busy: Bool { running != nil }

    /// The editor's text changed: it is saved as soon as no other save is on its way.
    public func edited(_ text: String) {
        guard !dropping else { return }
        pending = text
        guard text != saved || unanswered != nil else { return meet() }
        start()
    }

    /// Wait until everything handed over is saved (or a save failed).
    public func flush() async {
        if let text = await current?() { pending = text }
        if hasUnsaved { start() } else { meet() }
        await running?.value
    }

    /// The editor holds what the server does, however it came to: what is changed next is made from that. Told from an older
    /// text, a word both had written and the operator then deleted would come back.
    private func meet() {
        guard running == nil, unanswered == nil, let pending, pending == saved else { return }
        base = pending                                          // as the editor writes it: an accent has two ways
    }

    /// The editor's text as it is typed, before it is handed over (`edited`): it may be the server's for a moment only.
    public func typing(_ text: String) {
        guard running == nil, unanswered == nil, text == saved else { return }
        pending = text
        meet()
    }

    /// The instance's changes that the editor refused when they came, put in now that nothing is being typed.
    public func catchUp() async {
        guard running == nil, !hasUnsaved, base != saved else { return }
        start { saver in
            let text = saver.saved
            guard await saver.apply?(text, saver.base) ?? true else { return }
            saver.base = text
            await saver.reread()
        }
        await running?.value
    }

    /// Whether this version, the last one told, is taken in.
    public func knows(_ sha: String) -> Bool { sha == self.sha || sha == settled }

    /// The operator drops what is not saved: nothing more is sent, nor read from the editor.
    public func drop() {
        dropping = true
        pending = nil
        unanswered = nil
        apply = nil
        current = nil
        running?.cancel()
    }

    /// The server's version as a poll read it. One this editor already knows (its own save, an older read) changes
    /// nothing; a new one (the instance wrote) is shown at once when the editor holds nothing unsaved, else merged.
    public func remote(text: String, sha: String) async {
        guard !dropping, !knows(sha) else {
            if sha == self.sha { settled = sha }
            return
        }
        if showing, !known.contains(sha) { next = (text, sha) }
        guard running == nil else { missed = sha; return }
        guard unanswered == nil else {                          // it may be that very save: settled first
            missed = sha
            start()
            return
        }
        let now = await current?() ?? pending ?? saved
        guard !dropping, !knows(sha) else { return }
        guard running == nil else { missed = sha; return }
        guard now == saved, !known.contains(sha) else {
            if now != saved { pending = now }
            missed = sha                                        // taken in once the server has answered, not before
            start()
            return
        }
        // As one with the saves: what is typed into the new version is not sent as made from the old one.
        start { await $0.show(text, sha: sha) }
        await running?.value
    }

    /// The server's newer version, and any that comes while it is put in. Typed over meanwhile, it is merged as any
    /// other change.
    private func show(_ text: String, sha: String) async {
        showing = true
        defer { showing = false; next = nil }
        var version: (text: String, sha: String)? = (text, sha)
        while let (text, sha) = version {
            let read = saved
            next = nil
            known.insert(sha)
            settled = sha
            self.sha = sha
            saved = text
            let shown = await apply?(text, read) ?? true
            if shown {
                base = text
                pending = nil                                   // handed over before the change, and in it
            }
            await reread()
            version = shown && pending == nil ? next : nil
        }
    }

    /// What is unsaved is what the editor holds now; where it cannot say, what it last handed over.
    private func reread() async {
        guard let now = await current?() else { return }
        pending = now == saved ? nil : now
        if now == saved { base = now }
    }

    private func start(first: (@MainActor (DocumentAutosaver) async -> Void)? = nil) {
        guard running == nil else { return }
        running = Task { [weak self] in
            if let self {
                await first?(self)
                await self.loop()
            }
            self?.running = nil
        }
    }

    private func loop() async {
        while !dropping {
            if missed == sha { settled = sha }
            let behind = missed.flatMap { knows($0) ? nil : $0 }
            missed = behind
            // With nothing typed, the text it was made from: the server changes nothing, and says what it holds.
            let asks = unanswered.map { $0.asked || $0.text != (pending ?? saved) } ?? false
            if asks { unanswered?.asked = true }
            guard let text = asks ? base : unanswered?.text ?? typed ?? (behind == nil ? nil : base) else {
                if let pending, pending == saved { base = pending }     // as `meet`
                return
            }
            let id = unanswered?.id ?? (text == base ? "" : UUID().uuidString)
            status = .saving
            let answer: DocAutosaveResponse
            do {
                answer = try await save(text, base, id)
            } catch {
                if dropping { return }
                let failure = APIError.from(error)
                status = .failed(failure?.message ?? error.localizedDescription)
                // A refusal (the document is gone, the path is refused) waits for the next change; the network is
                // tried again on its own.
                if let status = failure?.status, (400..<500).contains(status), status != 408, status != 429 {
                    if asks { return }
                    // One sent before may be in all the same: asked about, not sent again.
                    if unanswered != nil { unanswered?.asked = true; continue }
                    if typed != nil, pending != text { continue }
                    return
                }
                if text != base, unanswered == nil { unanswered = (text, id, false) }
                try? await Task.sleep(for: retryDelay)
                if Task.isCancelled { return }
                continue
            }
            if dropping { return }
            if asks, let sent = unanswered {
                unanswered = nil
                let mine = pending ?? saved
                // It is in: what was typed since is told from it. An older server does not say.
                if answer.known ?? (answer.text == sent.text) { base = sent.text }
                saved = answer.text
                sha = answer.sha
                known.insert(answer.sha)
                conflicts += answer.conflicts
                dropped += answer.dropped
                pending = mine == saved ? nil : mine
                if mine == saved { base = mine }
                status = .saved(merged: false)
                continue
            }
            unanswered = nil
            if let behind {                                     // it was there before this was asked: it is in the answer
                known.insert(behind)
                settled = behind
                if missed == behind { missed = nil }
            }
            sha = answer.sha
            known.insert(answer.sha)
            saved = answer.text
            conflicts += answer.conflicts                       // each is told until Edit is left, whatever is saved next
            dropped += answer.dropped
            let merged = answer.text != text
            if merged {
                // The instance's changes came back with it: shown only if the operator has not typed since.
                if await apply?(answer.text, text) ?? true {
                    base = answer.text
                    pending = nil                               // handed over before the change, and in it
                    await reread()
                } else {
                    base = text
                    await reread()
                    // The very text sent, refused all the same (a letter being composed): the next change brings them in.
                    if pending == text { pending = nil }
                }
            } else {
                base = text
                if pending == text { pending = nil }
            }
            status = .saved(merged: merged)
        }
    }
}
