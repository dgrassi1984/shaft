import Foundation
import Testing

/// What keeps the chat screen quick (measured on a Release build against `fixture_server.py act rich`, 2026-11-26):
/// each pin names the stall that came back without it.
struct ChatPerformancePinTests {
    private var appSources: URL {
        URL(filePath: #filePath)
            .deletingLastPathComponent()  // SHAFTKitTests
            .deletingLastPathComponent()  // Tests
            .deletingLastPathComponent()  // SHAFTKit
            .deletingLastPathComponent()  // Packages
            .deletingLastPathComponent()  // shaft
    }

    private func source(_ path: String) throws -> String {
        try String(contentsOf: appSources.appending(path: path), encoding: .utf8)
    }

    @Test("SwiftUI symbol pulses kept a covered Mac window at 8–37% CPU during a cycle")
    func coveredWindowPulsesStayOffTheSwiftUIUpdateLoop() throws {
        for directory in ["Shared/Root", "Shared/Feed"] {
            let folder = appSources.appending(path: directory)
            let files = try FileManager.default.subpathsOfDirectory(atPath: folder.path())
            for file in files where file.hasSuffix(".swift") {
                let code = try source("\(directory)/\(file)")
                #expect(!code.contains(".symbolEffect(.pulse"), "Found a SwiftUI pulse in \(file)")
            }
        }
        let symbol = try source("Shared/Design/PulsingSymbol.swift")
        #expect(symbol.contains("CABasicAnimation(keyPath: \"opacity\")"))
    }

    /// An eager VStack built, rendered and measured all 80 turns at every chat switch: the main thread was held
    /// 650–690 ms per switch, and a streaming reply stalled it 100–290 ms at a time.
    @Test func theFeedBuildsOnlyTheRowsOnScreen() throws {
        let feed = try source("Shared/Feed/FeedView.swift")
        #expect(feed.contains("LazyVStack(alignment: .leading, spacing: style.spacing.turn) { feedRows(newest: newest) }"))
        // Every row is built only after a lazy scroll view was blank (`FeedRebuild`), and the choice is between whole
        // scroll views: an `if` around the stack inside one made long chats open blank more often (2026-12-23).
        #expect(feed.contains("if rebuild.eager {\n            chrome(ScrollView {\n                VStack(alignment: .leading, spacing: style.spacing.turn) { feedRows(newest: newest) }"))
        #expect(feed.components(separatedBy: " VStack(alignment: .leading, spacing: style.spacing.turn").count == 2)
    }

    /// Regression (v0.80.0, chat blank until scrolled): with the lazy feed, a scroll to the bottom edge goes to the end
    /// of an estimated height (19,004 pt for a feed that measured 7,805), past the last row, and nothing is built
    /// there until a wheel event moves it: reopening a long chat showed an empty feed 3 times in 5. A scroll to the
    /// foot by id builds and places the last rows; the foot carries the bottom margin, so its end is the feed's end.
    @Test func theFeedLandsOnItsEndByIdNotOnAnEstimatedEdge() throws {
        let feed = try source("Shared/Feed/FeedView.swift")
        #expect(!feed.contains("scrollTo(edge: .bottom)"))
        #expect(feed.contains("@State private var position = ScrollPosition(id: Self.bottomID, anchor: .bottom)"))
        #expect(feed.contains("private func stickToBottom() { stick(to: Self.bottomID) }"))
        #expect(feed.contains("Color.clear.frame(height: max(metrics.fade - style.spacing.turn + 1, 1)).id(Self.bottomID)"))
        #expect(!feed.contains(".padding(.bottom, metrics.fade - Design.Space.turn)"))
        // A resize could still leave it past its last row, blank until scrolled and beyond (fuzzed on the Mac, 2026-12-11).
        #expect(feed.contains(".task(id: stranded) {"))
        #expect(feed.contains("end.follows && !end.landing && !rows.isEmpty && !lastDrawn && (!showsRows || stoppedAt != rows.last?.id)"))
        // Moves in the same scroll view could change nothing for ten seconds, then left it blank (2026-12-23).
        #expect(feed.contains("guard rebuild.again() else { break }"))
        // Only a blank feed is made anew (a row's unsent choice goes with it), and only a landing or the reader gives the tries back.
        #expect(feed.contains("blanks = blank || pretend ? blanks + 1 : 0"))
        #expect(feed.contains("if rests >= 3 {\n            rescues = 0\n            rebuild.landed()"))
        #expect(feed.components(separatedBy: "rebuild.landed()").count == 3)
        // The last row's marker can miss its report with the row in full view: the feed went up and down for nine seconds
        // (operator's Mac, 2026-12-23). The scroll view's own report counts too, and a feed that shows rows is not moved on.
        #expect(feed.contains(".onScrollTargetVisibilityChange(idType: String.self"))
        #expect(feed.contains("return lastReported || visible.withLock { $0.contains(last) }"))
        #expect(feed.contains("if atEnd && !there && !blank && !pretend && moves >= FeedRebuild.movesBefore {\n                stoppedAt = rows.last?.id\n                rescues = 0"))
        // A row taken away without its marker saying so must not pass for one on screen.
        #expect(feed.contains("if !shows { lastOnScreen = nil }"))
        // Measuring each row made long chats open blank more often (2026-12-23).
        #expect(!feed.contains(".onGeometryChange(for:"))
        // A blank feed the reader keeps wheeling at is not made anew without end.
        #expect(feed.contains("if !blank {"))
        #expect(feed.contains(".id(rebuild.count)"))
    }

    /// The distance to the end in points was view state: every wheel event re-evaluated the whole feed (28–34 fps
    /// scrolling a long chat at 75 Hz). Only a change of band may update the feed.
    @Test func scrollingUpdatesTheFeedOnlyWhenTheDistanceBandChanges() throws {
        let feed = try source("Shared/Feed/FeedView.swift")
        #expect(feed.contains("@State private var end = FeedEnd()"))
        #expect(feed.contains(".onScrollGeometryChange(for: FeedEnd.Distance.self)"))
        #expect(!feed.contains(".onScrollGeometryChange(for: CGFloat.self) { geometry in\n            geometry.contentSize.height + geometry.contentInsets.bottom"))
    }

    /// A message's view is built again each time it scrolls into sight or its chat opens: it takes its rendering from
    /// the cache instead of parsing the Markdown again.
    @Test func theMacMessageTextComesFromTheRenderCache() throws {
        let text = try source("macOS/MessageTextView.swift")
        #expect(text.contains("view.show(RenderCache.rendered(key) {"))
    }

    /// Stalls are logged in every build, so a slow click on the operator's own device can be read back.
    @Test func bothAppsWatchTheMainThread() throws {
        #expect(try source("macOS/SHAFTApp.swift").contains("HitchMonitor.start()"))
        #expect(try source("iOS/SHAFTApp.swift").contains("HitchMonitor.start()"))
    }

    /// A dev run's recorder sent the operator's real pending recordings to the fixture server it was paired with.
    @Test func aDevRunKeepsItsRecordingsInItsOwnFolder() throws {
        #expect(try source("macOS/SHAFTApp.swift").contains("folder: MacDevSession.directory?.appending(path: \"Meetings\""))
    }
}
