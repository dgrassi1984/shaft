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
            if asking { return go() }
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
        let goes = await QuitReview.run(steps.pages, limit: limit, late: late, attended: { !unattended }, ask: { lost in
            asking = true
            defer { asking = false }
            return await steps.ask(lost)
        })
        if goes, let close = steps.talk() { await close(.seconds(unattended ? 3 : 10)) }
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

    /// The quit asked for by `steps.quit` did not happen: the next one starts afresh.
    public func stayed() {
        cleared = false
        gone = false
    }

    /// A task cannot run while another shows an alert. Not begun by now, the Mac's quit goes on without it, and an ordinary
    /// one is given up, so that the app does not quit by itself once the alert is answered. True: it was given up.
    public func held() -> Bool {
        guard running, !begun else { return false }
        if owed {
            leave()
            return false
        }
        running = false
        return true
    }

    public var waitsToBegin: Bool { running && !begun }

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
    let box = Waited<T>()
    Task {
        let value = await work()
        if box.waits { box.value = value } else { late(value) }
    }
    let end = ContinuousClock.now + limit
    while box.value == nil, .now < end { try? await Task.sleep(for: .milliseconds(20)) }
    box.waits = false
    return box.value
}

@MainActor
private final class Waited<T> {
    var value: T?
    var waits = true
}
