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

        public init(name: String, settle: @escaping @MainActor () async -> String?,
                    reopen: @escaping @MainActor () -> Void) {
            self.name = name
            self.settle = settle
            self.reopen = reopen
        }
    }

    /// Whether the app may quit. `late`: what is said of a page that gave no answer in time. `attended` is read at the end:
    /// a shutdown may begin while the pages are being saved.
    public static func run(_ pages: @MainActor () -> [Page], limit: Duration = .seconds(5), late: String,
                           attended: @MainActor () -> Bool, ask: @MainActor ([String]) async -> Bool) async -> Bool {
        let end = ContinuousClock.now + limit
        var held = pages()
        let outcome = Outcome()
        var lost = await settle(held, until: end, late: late, outcome)
        if !held.isEmpty {
            // Again: one with nothing to save may have been written in while another was saved, or could not be.
            held = pages()
            lost = await settle(held, until: max(end, .now + .seconds(1)), late: late, outcome)
        }
        if lost.isEmpty || !attended() { return true }
        if await ask(lost) { return true }
        outcome.stays = true
        held.forEach { $0.reopen() }
        return false
    }

    /// A page with something being written in a sheet over it (`writing`): the page's own text is saved all the same, and
    /// both are told.
    public static func settle(writing: String?, saving: @MainActor () async -> String?) async -> String? {
        let told = [await saving(), writing].compactMap { $0 }
        return told.isEmpty ? nil : told.joined(separator: " ")
    }

    private final class Outcome { var stays = false }

    private static func settle(_ pages: [Page], until end: ContinuousClock.Instant, late: String,
                               _ outcome: Outcome) async -> [String] {
        final class Answers { var given: [Int: String?] = [:] }
        let answers = Answers()
        for (n, page) in pages.enumerated() {
            Task {
                answers.given.updateValue(await page.settle(), forKey: n)
                if outcome.stays { page.reopen() }
            }
        }
        while answers.given.count < pages.count, .now < end { try? await Task.sleep(for: .milliseconds(20)) }
        return pages.enumerated().compactMap { n, page in
            guard let answer = answers.given[n] else { return "\(page.name): \(late)" }
            return answer.map { "\(page.name): \($0)" }
        }
    }
}
