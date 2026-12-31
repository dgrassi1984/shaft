import Foundation

/// Before the app quits: every page that holds something is saved, all at once and for a few seconds at most. If something
/// would still be lost, the operator is asked once, told what. Nobody is asked when the Mac itself is shutting down,
/// restarting or logging out: that is not held up.
@MainActor
public enum QuitReview {
    public struct Page {
        public var name: String
        /// Saves what the page holds and closes it to typing; why something would be lost, nil: nothing would.
        public var settle: @MainActor () async -> String?
        /// The app stays: the page takes typing again. Called again when one still settling is done, which closes it.
        public var reopen: @MainActor () -> Void
        /// The sheet open over its window, if any.
        public var sheet: Sheet?
        let turn: Turn

        public init(name: String, turn: Turn = Turn(), sheet: Sheet? = nil, settle: @escaping @MainActor () async -> String?,
                    reopen: @escaping @MainActor () -> Void) {
            self.turn = turn
            self.sheet = sheet
            self.name = name
            self.settle = settle
            self.reopen = reopen
        }

        /// What would be lost with it: its own text, and what is in the sheet.
        fileprivate var holds: [AnyObject] {
            guard let sheet else { return [turn] }
            return sheet.says == nil ? [sheet.panel] : [turn, sheet.panel]
        }
    }

    /// A sheet open over a window. `says`: what its page tells of what is being written in it; nil: it is told of as whatever
    /// it is.
    public struct Sheet {
        let window: AnyObject
        let panel: AnyObject
        let says: String?
        public init(over window: AnyObject, panel: AnyObject, says: String? = nil) {
            self.window = window
            self.panel = panel
            self.says = says
        }
    }

    /// What was said to be lost anyway, not asked about again: these pages and sheets, kept so that no other is taken for them.
    @MainActor
    public final class Accepted {
        fileprivate var pages: [ObjectIdentifier: AnyObject] = [:]
        public nonisolated init() {}
    }

    /// Whose turn it is with a page, one for as long as the page lives: a window's close may ask it, and then a quit. The
    /// last to ask says whether it is opened again, also once one that was called off is done with it.
    @MainActor
    public final class Turn {
        fileprivate var outcome: Outcome?
        public nonisolated init() {}
    }

    /// Whether the app may quit. `late`: what is said of a page that gave no answer in time. `attended` is read at the end:
    /// a shutdown may begin while the pages are being saved.
    public static func run(_ pages: @MainActor () -> [Page], limit: Duration = .seconds(5), late: String, accepted: Accepted = Accepted(),
                           attended: @MainActor () -> Bool, ask: @MainActor ([String]) async -> Bool) async -> Bool {
        let end = ContinuousClock.now + limit
        var held = once(pages())
        let outcome = Outcome()
        let answers = Answers()
        var lost = await settle(held, until: end, late: late, outcome, answers)
        if !held.isEmpty {
            // Again: one with nothing to save may have been written in while another was saved, or could not be.
            held = once(pages())
            lost = await settle(held, until: max(end, .now + .seconds(1)), late: late, outcome, answers)
        }
        lost.removeAll { $0.page.holds.allSatisfy { accepted.pages[ObjectIdentifier($0)] != nil } }
        if lost.isEmpty || !attended() { return true }
        if await ask(lost.map(\.why)) {
            for one in lost.flatMap(\.page.holds) { accepted.pages[ObjectIdentifier(one)] = one }
            return true
        }
        outcome.stays = true
        held.forEach(reopen)
        return false
    }

    /// Without the sheets whose page says itself what is being written in them.
    private static func once(_ pages: [Page]) -> [Page] {
        let told = pages.compactMap(\.sheet).filter { $0.says != nil }
        return pages.filter { page in
            guard let sheet = page.sheet, sheet.says == nil else { return true }
            return !told.contains { $0.window === sheet.window }
        }
    }

    /// A page with something being written in a sheet over it (`writing`): the page's own text is saved all the same, and
    /// both are told.
    public static func settle(writing: String?, saving: @MainActor () async -> String?) async -> String? {
        let told = [await saving(), writing].compactMap { $0 }
        return told.isEmpty ? nil : told.joined(separator: " ")
    }

    fileprivate final class Outcome { var stays = false }
    /// What each page last said, by its turn.
    private final class Answers { var said: [ObjectIdentifier: String] = [:] }

    private static func reopen(_ page: Page) {
        if page.turn.outcome?.stays == true { page.reopen() }
    }

    private static func settle(_ pages: [Page], until end: ContinuousClock.Instant, late: String,
                               _ outcome: Outcome, _ answers: Answers) async -> [(page: Page, why: String)] {
        final class Given { var given: [Int: String?] = [:] }
        let these = Given()
        for (n, page) in pages.enumerated() {
            page.turn.outcome = outcome
            Task {
                these.given.updateValue(await page.settle(), forKey: n)
                reopen(page)
            }
        }
        while these.given.count < pages.count, .now < end { try? await Task.sleep(for: .milliseconds(20)) }
        return pages.enumerated().compactMap { n, page in
            let id = ObjectIdentifier(page.turn)
            guard let answer = these.given[n] else {
                // Not done this time: what it said before tells more, and its sheet is told of in any case.
                let said = answers.said[id] ?? late, sheet = page.sheet?.says
                return (page, "\(page.name): " + (sheet.map { said.contains($0) ? said : "\(said) \($0)" } ?? said))
            }
            answers.said[id] = answer
            return answer.map { (page, "\(page.name): \($0)") }
        }
    }
}
