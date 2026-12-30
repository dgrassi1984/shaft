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
        /// The app stays: the page takes typing again.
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
                           attended: @MainActor () -> Bool, ask: @MainActor ([String]) -> Bool) async -> Bool {
        let end = ContinuousClock.now + limit
        var held = pages()
        var lost = await settle(held, until: end, late: late)
        if lost.isEmpty, !held.isEmpty {
            // Again: one with nothing to save may have been written in while another was saved.
            held = pages()
            lost = await settle(held, until: max(end, .now + .seconds(1)), late: late)
        }
        if lost.isEmpty || !attended() || ask(lost) { return true }
        held.forEach { $0.reopen() }
        return false
    }

    private static func settle(_ pages: [Page], until end: ContinuousClock.Instant, late: String) async -> [String] {
        final class Answers { var given: [Int: String?] = [:] }
        let answers = Answers()
        for (n, page) in pages.enumerated() {
            Task { answers.given.updateValue(await page.settle(), forKey: n) }
        }
        while answers.given.count < pages.count, .now < end { try? await Task.sleep(for: .milliseconds(20)) }
        return pages.enumerated().compactMap { n, page in
            guard let answer = answers.given[n] else { return "\(page.name): \(late)" }
            return answer.map { "\(page.name): \($0)" }
        }
    }
}
