import Foundation

/// What the app answers each time it is asked to quit.
///
/// An ordinary quit (⌘Q, the menu, an update) is turned down while the pages are saved, and the app then quits by itself:
/// put off instead, AppKit takes a second ⌘Q as leave to go at once, and what was being saved or asked about is lost
/// (measured, macOS 27). A shutdown, a restart or a logout is put off, as turning it down would call it off.
@MainActor
public final class AppQuit {
    public enum Answer { case now, later, no }

    public struct Steps {
        /// The pages that hold something; empty: nothing to save.
        public var pages: @MainActor () -> [QuitReview.Page]
        /// Whether to quit and lose these.
        public var ask: @MainActor ([String]) async -> Bool
        /// A live talk is closed within the time given; nil: there is none.
        public var talk: @MainActor () -> (@MainActor (Duration) async -> Void)?
        /// No time for a talk any more: what it has not sent is kept.
        public var keepTalk: @MainActor () -> Void
        /// The app goes: whatever else has to be stopped.
        public var finish: @MainActor () -> Void
        /// The answer to a quit that was put off.
        public var reply: @MainActor (Bool) -> Void
        /// Quits the app: it asks here again.
        public var quit: @MainActor () -> Void

        public init(pages: @escaping @MainActor () -> [QuitReview.Page], ask: @escaping @MainActor ([String]) async -> Bool,
                    talk: @escaping @MainActor () -> (@MainActor (Duration) async -> Void)?,
                    keepTalk: @escaping @MainActor () -> Void, finish: @escaping @MainActor () -> Void,
                    reply: @escaping @MainActor (Bool) -> Void, quit: @escaping @MainActor () -> Void) {
            self.pages = pages
            self.ask = ask
            self.talk = talk
            self.keepTalk = keepTalk
            self.finish = finish
            self.reply = reply
            self.quit = quit
        }
    }

    private let steps: Steps
    private let late: String
    private let limit: Duration
    /// Pages are being saved, or asked about.
    public private(set) var running = false
    private var asking = false
    /// The task that saves has begun; `quits`: which quit it is of.
    private var begun = false
    private var quits = 0
    /// The Mac is going: nobody is asked.
    private var unattended = false
    /// AppKit waits for `reply`.
    private var owed = false
    private var cleared = false
    private var gone = false

    public init(late: String, limit: Duration = .seconds(5), steps: Steps) {
        self.late = late
        self.limit = limit
        self.steps = steps
    }

    public func asked(byMac: Bool) -> Answer {
        if cleared { return go() }
        if running {
            guard byMac else { return .no }                     // already on its way
            // The question is up: everything that can be saved is.
            if asking {
                running = false
                return go()
            }
            unattended = true
            owed = true
            return .later
        }
        guard steps.talk() != nil || !steps.pages().isEmpty else { return go() }
        running = true
        unattended = byMac
        owed = byMac
        begun = false
        quits += 1
        Task { [quits] in await run(quits) }
        return byMac ? .later : .no
    }

    private func run(_ quit: Int) async {
        guard running, quits == quit else { return }            // answered without it
        begun = true
        let accepted = QuitReview.Accepted()
        var goes = await review(limit, accepted)
        if goes, !gone, let close = steps.talk() {
            await close(.seconds(unattended ? 3 : 10))
            // Something may have been typed meanwhile, in a page opened since too. No talk is waited for after this.
            if !gone { goes = await review(min(limit, .seconds(2)), accepted) }
        }
        guard !gone else { return }
        running = false
        unattended = false
        if owed {
            owed = false
            if goes { _ = go() }
            steps.reply(goes)
        } else if goes {
            cleared = true
            steps.quit()
        }
    }

    private func review(_ limit: Duration, _ accepted: QuitReview.Accepted) async -> Bool {
        await QuitReview.run(steps.pages, limit: limit, late: late, accepted: accepted, attended: { !unattended }, ask: { lost in
            asking = true
            defer { asking = false }
            return await steps.ask(lost)
        })
    }

    /// The quit asked for by `steps.quit` did not happen: the next one starts afresh.
    public func stayed() {
        cleared = false
        gone = false
    }

    /// A task cannot run while another shows an alert, `waited` since the quit was asked for. The Mac's quit goes on without
    /// it, not begun or not done in time. An ordinary one not begun is given up, so that the app does not quit by itself once
    /// the alert is answered; one that has begun goes on then. True: it was given up.
    public func held(for waited: Duration) -> Bool {
        guard watched else { return false }
        if owed {
            if waited >= (begun ? limit + .seconds(8) : .seconds(1.5)) { leave() }
            return false
        }
        guard waited >= .seconds(1.5) else { return false }
        running = false
        return true
    }

    /// `held` is to be asked again and again.
    public var watched: Bool { running && (owed || !begun) }

    /// No time is left: the Mac's quit cannot be saved for, or the app is going whatever is still being saved.
    public func leave() {
        guard !gone else { return }
        running = false
        _ = go()
        guard owed else { return }
        owed = false
        steps.reply(true)
    }

    private func go() -> Answer {
        if !gone {
            gone = true
            if steps.talk() != nil { steps.keepTalk() }
            steps.finish()
        }
        return .now
    }
}

/// What `work` gives within `limit`, nil: it is still at it. Its answer then goes to `late`.
@MainActor
public func within<T: Sendable>(_ limit: Duration, late: @escaping @MainActor (T) -> Void = { _ in },
                                of work: @escaping @MainActor () async -> T) async -> T? {
    await withCheckedContinuation { continuation in
        var waits: CheckedContinuation<T?, Never>? = continuation
        let end = Task {
            try? await Task.sleep(for: limit)
            waits?.resume(returning: nil)
            waits = nil
        }
        Task {
            let value = await work()
            guard let waiting = waits else { return late(value) }
            waits = nil
            waiting.resume(returning: value)
            end.cancel()
        }
    }
}

/// The same thing asked more than once: an answer that comes late counts only if nothing was asked since.
@MainActor
public final class LatestAsked {
    public private(set) var asked = 0

    public init() {}

    /// The number of the request about to be made, to tell afterwards whether it is still the last (`asked`).
    public func next() -> Int {
        asked += 1
        return asked
    }

    public func within<T: Sendable>(_ limit: Duration, asked mine: Int, late: @escaping @MainActor (T) -> Void,
                                    of work: @escaping @MainActor () async -> T) async -> T? {
        await SHAFTKit.within(limit, late: { if mine == self.asked { late($0) } }, of: work)
    }
}

/// What is waited for from a page that may have stopped answering. The wait itself has no limit, as its answer says what the
/// page holds and has to be taken in whenever it comes; whoever goes on without it is told that it is silent.
@MainActor
public final class PageAsks {
    private var since: [Int: ContinuousClock.Instant] = [:]
    private var asks = 0
    private let patience: Duration

    public init(patience: Duration) { self.patience = patience }

    public func ask<T>(_ work: @MainActor () async -> T) async -> T {
        asks += 1
        let ask = asks
        since[ask] = .now
        defer { since[ask] = nil }
        return await work()
    }

    private func silent(from start: ContinuousClock.Instant) -> Bool {
        since.values.contains { max($0, start) + patience < .now }
    }

    /// Whether `work` was done before the page was silent for as long as `patience`, counted from here: one thing it never
    /// answered before does not keep the next from being tried. However long it takes otherwise (a save tried again offline).
    /// It goes on by itself all the same, and then `late` is told.
    public func answers(late: @escaping @MainActor () -> Void = {}, during work: @escaping @MainActor () async -> Void) async -> Bool {
        final class State { var done = false, left = false }
        let state = State(), start = ContinuousClock.now
        Task {
            await work()
            state.done = true
            if state.left { late() }
        }
        while !state.done, !silent(from: start) { try? await Task.sleep(for: .milliseconds(20)) }
        state.left = !state.done
        return state.done
    }
}
