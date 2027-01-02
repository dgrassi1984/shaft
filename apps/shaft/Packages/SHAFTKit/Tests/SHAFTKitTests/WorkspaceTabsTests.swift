import Foundation
import Testing
@testable import SHAFTKit

@MainActor
struct WorkspaceTabsTests {
    private func withTabs(_ body: (WorkspaceTabs, UserDefaults) throws -> Void) throws {
        let suite = "shaft.tests.workspace-tabs.\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        try body(WorkspaceTabs(defaults: defaults), defaults)
    }

    private func doc(_ path: String, instance: String = "example") -> TabPageContent {
        .document(instance: instance, path: path)
    }

    @Test func contentUsesSidebarIdentityAndTargets() throws {
        let document = doc("notes/x.md")
        let artifact = TabPageContent.artifact(instance: "example", slug: "plan")
        let meeting = TabPageContent.meeting(id: "123")
        #expect(document.id == "example/doc:notes/x.md")
        #expect(artifact.id == "example/plan")
        #expect(meeting.id == "meeting:123")
        #expect(document.instance == "example")
        #expect(artifact.instance == "example")
        #expect(meeting.instance == nil)
        #expect(document.pin == SidebarPin(instance: "example", document: "notes/x.md"))
        #expect(artifact.pin == SidebarPin(instance: "example", slug: "plan", title: "plan", version: ""))
        #expect(meeting.pin == nil)
        #expect(TabPageContent.target("notes/artifacts/plan/", instance: "example") == artifact)
        #expect(TabPageContent.target("notes/x.md", instance: "example") == document)
        #expect(TabPageContent.target("notes/artifacts/plan/file.md", instance: "example")
                == doc("notes/artifacts/plan/file.md"))

        try withTabs { tabs, _ in
            #expect(tabs.homeVisible && tabs.visible.isEmpty && tabs.current == nil)
            tabs.open(document)
            tabs.open(artifact)
            tabs.open(meeting)
            #expect(tabs.tabs.map(\.title) == ["x.md", "plan", "Meeting"])
            #expect(tabs.current?.content == meeting)
        }
    }

    @Test func opensInOrderAndUpdatesAnExistingTab() throws {
        try withTabs { tabs, _ in
            let a = tabs.open(doc("a"))
            let b = tabs.open(doc("b"))
            tabs.select(a)
            let c = tabs.open(doc("c"), cid: "old", archived: true)
            #expect(tabs.tabs.map(\.id) == [a, c, b])
            tabs.select(a)
            let d = tabs.open(doc("d"), background: true)
            let e = tabs.open(doc("e"), background: true)
            #expect(tabs.tabs.map(\.id) == [a, d, e, c, b])
            #expect(tabs.selected == a)
            tabs.close(e)
            let next = tabs.open(doc("e"), background: true)
            #expect(next == e)
            #expect(tabs.tabs.map(\.id) == [a, d, e, c, b])
            #expect(tabs.open(doc("c"), title: "Current", cid: "new", background: true) == c)
            #expect(tabs.selected == a)
            #expect(tabs.tabs.map(\.id) == [a, d, e, c, b])
            #expect(tabs.tabs.first { $0.id == c }?.cid == "new")
            #expect(tabs.tabs.first { $0.id == c }?.archived == false)
            tabs.open(doc("c"), archived: true)
            #expect(tabs.current?.id == c)
            #expect(tabs.current?.title == "Current")
            #expect(tabs.current?.cid == nil)
            #expect(tabs.current?.archived == true)

            tabs.setPinned(c, true)
            let f = tabs.open(doc("f"))
            #expect(tabs.tabs.map(\.id) == [c, a, d, e, b, f])
            tabs.select(nil)
            let g = tabs.open(doc("g"), background: true)
            let h = tabs.open(doc("h"), background: true)
            #expect(tabs.tabs.map(\.id) == [c, a, d, e, b, f, g, h])
            #expect(tabs.selected == nil)
        }
    }

    @Test func positionsAndStepsIncludeTheFixedHome() throws {
        try withTabs { tabs, _ in
            tabs.select(position: 9)
            tabs.step(Int.min)
            #expect(tabs.selected == nil)
            let ids = (1...10).map { tabs.open(doc(String($0))) }
            tabs.select(position: 1)
            #expect(tabs.selected == nil)
            tabs.step(-1)
            #expect(tabs.selected == ids.last)
            tabs.step(1)
            #expect(tabs.selected == nil)
            tabs.select(position: 2)
            #expect(tabs.selected == ids[0])
            tabs.select(position: 9)
            #expect(tabs.selected == ids.last)
            tabs.select(position: 0)
            tabs.select(position: Int.max)
            tabs.select("missing")
            #expect(tabs.selected == ids.last)
            tabs.step(3)
            #expect(tabs.selected == ids[1])
            tabs.step(-2)
            #expect(tabs.selected == nil)
        }
    }

    @Test func closesSelectNeighborsAndReopensAtTheirGroupIndex() throws {
        try withTabs { tabs, _ in
            let a = tabs.open(doc("a"))
            let b = tabs.open(doc("b"))
            let c = tabs.open(doc("c"), title: "C", cid: "thread", archived: true)
            tabs.setPinned(a, true)
            tabs.setPinned(b, true)
            tabs.select(a)
            tabs.close(a)
            #expect(tabs.selected == b)
            #expect(tabs.canReopen)
            #expect(tabs.reopen() == a)
            #expect(tabs.current?.pinned == true)
            #expect(tabs.tabs.map(\.id) == [a, b, c])
            tabs.select(c)
            tabs.close(b)
            #expect(tabs.selected == c)
            tabs.close(c)
            #expect(tabs.selected == a)
            tabs.close(a)
            #expect(tabs.selected == nil && tabs.tabs.isEmpty)
            #expect(tabs.reopen() == a)
            #expect(tabs.reopen() == c)
            #expect(tabs.current?.title == "C")
            #expect(tabs.current?.cid == "thread")
            #expect(tabs.current?.archived == true)
            #expect(tabs.reopen() == b)
            #expect(tabs.tabs.map(\.id) == [a, b, c])
            #expect(!tabs.canReopen)
            #expect(tabs.reopen() == nil)
        }
    }

    /// The Archive tab of a server that has no archive any more came back with Reopen Closed Tab.
    @Test func aForgottenTabIsNotReopened() throws {
        try withTabs { tabs, _ in
            let a = tabs.open(doc("a"))
            let gone = tabs.open(.place("archive"))
            tabs.close(a)
            tabs.close(gone)
            tabs.forget(gone)
            #expect(tabs.reopen() == a)
            #expect(!tabs.canReopen)
        }
    }

    @Test func closeOthersKeepsPinnedTabsAndReopenSkipsAlreadyOpenOnes() throws {
        try withTabs { tabs, _ in
            let a = tabs.open(doc("a"))
            let b = tabs.open(doc("b"))
            let c = tabs.open(doc("c"))
            let d = tabs.open(doc("d"))
            tabs.setPinned(a, true)
            tabs.closeOthers(keeping: b)
            #expect(tabs.tabs.map(\.id) == [a, b])
            tabs.open(doc("d"))
            #expect(tabs.reopen() == c)
            #expect(tabs.tabs.map(\.id) == [a, b, c, d])
            #expect(!tabs.canReopen)
            #expect(tabs.reopen() == nil)
        }
    }

    @Test func historyKeepsOnlyTwentyClosedTabs() throws {
        try withTabs { tabs, _ in
            let ids = (0...20).map { tabs.open(doc(String($0))) }
            for id in ids { tabs.close(id) }
            for id in ids.dropFirst().reversed() {
                #expect(tabs.reopen() == id)
            }
            #expect(!tabs.canReopen)
            #expect(tabs.reopen() == nil)
            #expect(tabs.tabs.count == 20)
        }
    }

    @Test func movingAndPinningRespectGroupsAndPreserveSplit() throws {
        try withTabs { tabs, _ in
            let a = tabs.open(doc("a"))
            let b = tabs.open(doc("b"))
            let c = tabs.open(doc("c"))
            let d = tabs.open(doc("d"))
            tabs.split(b, side: .leading)
            tabs.setPinned(b, true)
            tabs.setPinned(d, true)
            #expect(tabs.tabs.map(\.id) == [b, d, a, c])
            tabs.move(b, to: Int.max)
            #expect(tabs.tabs.map(\.id) == [d, b, a, c])
            tabs.move(c, to: Int.min)
            #expect(tabs.tabs.map(\.id) == [d, b, c, a])
            tabs.setPinned(b, false)
            #expect(tabs.tabs.map(\.id) == [d, b, c, a])
            tabs.move(b, to: 3)
            #expect(tabs.tabs.map(\.id) == [d, c, a, b])
            #expect(tabs.selected == b && tabs.beside == b && tabs.besideSide == .leading)
        }
    }

    @Test func splitReturnsWithHomeAndClosingBesideEndsIt() throws {
        try withTabs { tabs, _ in
            let a = tabs.open(doc("a"))
            let b = tabs.open(doc("b"))
            #expect(tabs.besideSide == .trailing && tabs.besideFraction == 0.5)
            tabs.split(a, side: .leading)
            #expect(tabs.selected == a && tabs.beside == a)
            #expect(tabs.homeVisible && tabs.visible == [a])
            tabs.noteSeen(a, mark: "1")
            tabs.select(b)
            #expect(!tabs.homeVisible && tabs.visible == [b] && tabs.beside == a)
            tabs.noteListed([a: "2"])
            #expect(tabs.changed == [a])
            tabs.select(nil)
            #expect(tabs.homeVisible && tabs.visible == [a])
            #expect(tabs.changed.isEmpty)
            tabs.select(position: 9)
            #expect(tabs.selected == b)
            tabs.resizeSplit(-1)
            #expect(tabs.besideFraction == 0.25)
            tabs.resizeSplit(1)
            #expect(tabs.besideFraction == 0.75)
            tabs.resizeSplit(.nan)
            #expect(tabs.besideFraction == 0.75)
            tabs.select(a)
            tabs.unsplit()
            #expect(tabs.selected == nil && tabs.beside == nil && tabs.visible.isEmpty)
            #expect(tabs.tabs.map(\.id) == [a, b])

            tabs.split(a, side: .trailing)
            tabs.close(a)
            #expect(tabs.selected == nil && tabs.beside == nil)
            #expect(tabs.reopen() == a)
            tabs.split(a, side: .trailing)
            tabs.select(b)
            tabs.close(a)
            #expect(tabs.selected == b && tabs.beside == nil)
        }
    }

    @Test func onlyBackgroundTabsWithAChangedMarkGetDots() throws {
        try withTabs { tabs, _ in
            let a = tabs.open(doc("a"))
            let b = tabs.open(doc("b"))
            let c = tabs.open(doc("c"))
            tabs.split(c, side: .leading)
            tabs.select(nil)
            tabs.noteListed([a: "1", b: "1", c: "1"])
            #expect(tabs.changed.isEmpty)
            tabs.noteListed([a: "2", b: "1", c: "2", "missing": "2"])
            #expect(tabs.changed == [a])
            tabs.noteListed([b: "2"])
            #expect(tabs.changed == [a, b])
            tabs.select(a)
            #expect(tabs.changed == [b])
            tabs.split(b, side: .trailing)
            #expect(tabs.changed.isEmpty)
            tabs.noteSeen(a, mark: "2")
            tabs.noteListed([a: "2", b: "3", c: "2"])
            #expect(tabs.changed.isEmpty)
            tabs.noteListed([a: "3", c: "3"])
            #expect(tabs.changed == [a, c])
            tabs.noteSeen(c, mark: nil)
            tabs.noteListed([c: "4"])
            #expect(tabs.changed == [a])
            tabs.close(a)
            #expect(tabs.changed.isEmpty)
        }
    }

    @Test func deletedInstancesDisappearFromOpenAndClosedTabs() throws {
        try withTabs { tabs, _ in
            let a = tabs.open(doc("a"))
            let b = tabs.open(doc("b", instance: "gone"))
            let c = tabs.open(doc("c", instance: "gone"))
            let meeting = tabs.open(.meeting(id: "1"))
            tabs.close(c)
            tabs.close(a)
            tabs.split(b, side: .trailing)
            tabs.setPinned(b, true)
            tabs.keepInstances(["example"])
            #expect(tabs.tabs.map(\.id) == [meeting])
            #expect(tabs.beside == nil && tabs.selected == nil)
            #expect(tabs.reopen() == a)
            #expect(!tabs.canReopen)
        }
    }

    @Test func savedSnapshotRestoresTabsSplitSelectionAndMarks() throws {
        try withTabs { tabs, defaults in
            let a = tabs.open(doc("a"))
            let b = tabs.open(doc("b"), cid: "thread", archived: true)
            let c = tabs.open(doc("c"))
            tabs.setPinned(b, true)
            tabs.setTitle(b, "Pinned")
            tabs.split(a, side: .leading)
            tabs.resizeSplit(0.65)
            tabs.noteSeen(a, mark: "v1")
            tabs.noteSeen(b, mark: "v1")
            tabs.noteListed([b: "v2"])
            tabs.close(c)

            let saved = try #require(defaults.data(forKey: "workspace.tabs"))
            let restored = WorkspaceTabs(defaults: defaults)
            #expect(restored.tabs == tabs.tabs)
            #expect(restored.selected == a && restored.beside == a)
            #expect(restored.besideFraction == 0.65 && restored.besideSide == .leading)
            #expect(restored.changed.isEmpty && !restored.canReopen)
            restored.select(a)
            restored.noteListed([a: "v1", b: "v2"])
            #expect(restored.changed == [b])
            #expect(defaults.data(forKey: "workspace.tabs") == saved)
        }
    }

    @Test func corruptSnapshotsAreEmptyOrRepaired() throws {
        try withTabs { tabs, defaults in
            defaults.set(Data("broken".utf8), forKey: "bad")
            let empty = WorkspaceTabs(defaults: defaults, key: "bad")
            #expect(empty.tabs.isEmpty && empty.selected == nil && empty.beside == nil)
            #expect(empty.besideFraction == 0.5 && empty.besideSide == .trailing)
            let a = tabs.open(doc("a"))
            let b = tabs.open(doc("b"))
            tabs.setPinned(b, true)
            let saved = try #require(defaults.data(forKey: "workspace.tabs"))
            var json = try #require(JSONSerialization.jsonObject(with: saved) as? [String: Any])
            let rows = try #require(json["tabs"] as? [[String: Any]])
            json["tabs"] = [rows[1], rows[0], rows[1]]
            json["selected"] = "missing"
            json["beside"] = "also missing"
            json["besideFraction"] = 2.0
            let malformed = try JSONSerialization.data(withJSONObject: json)
            defaults.set(malformed, forKey: "repair")
            let repaired = WorkspaceTabs(defaults: defaults, key: "repair")
            #expect(repaired.tabs.map(\.id) == [b, a])
            #expect(repaired.selected == nil && repaired.beside == nil)
            #expect(repaired.besideFraction == 0.75)
        }
    }

    /// Review finding (2026-12-18): tabs of the server paired before asked the new one for their pages.
    @Test func anotherServersTabsLeaveNothing() throws {
        try withTabs { tabs, defaults in
            tabs.open(doc("a.md"))
            tabs.split(tabs.open(doc("b.md")), side: .leading)
            tabs.close(doc("a.md").id)
            tabs.removeAll()
            #expect(tabs.tabs.isEmpty && tabs.homeVisible && tabs.beside == nil && !tabs.canReopen)
            #expect(WorkspaceTabs(defaults: defaults).tabs.isEmpty)
        }
    }

    @Test func aThreadIsATabOfItsInstance() throws {
        try withTabs { tabs, defaults in
            let thread = TabPageContent.chat(instance: "example", cid: "web-a")
            #expect(thread.id == "example/chat:web-a" && thread.instance == "example" && thread.pin == nil)
            #expect(tabs.reopens == nil)
            tabs.open(thread, title: "Budget")
            tabs.open(thread)
            #expect(tabs.tabs.map(\.title) == ["Budget"])
            #expect(WorkspaceTabs(defaults: defaults).current?.content == thread)
            tabs.close(thread.id)
            #expect(tabs.reopens == thread)
            tabs.keepInstances([])
            #expect(tabs.reopens == nil)
        }
    }

    @Test func aSectionAndAChosenIconAreKept() throws {
        try withTabs { tabs, defaults in
            let calendar = TabPageContent.place("calendar")
            #expect(calendar.id == "place:calendar" && calendar.instance == nil && calendar.pin == nil)
            tabs.open(calendar, title: "Calendar")
            tabs.setPinned(calendar.id, true)
            tabs.setIcon(calendar.id, TabIcon(symbol: "star.fill", tint: .orange))
            tabs.keepInstances([])                               // no instance's: it stays
            let kept = WorkspaceTabs(defaults: defaults).tabs
            #expect(kept.first?.content == calendar && kept.first?.icon == TabIcon(symbol: "star.fill", tint: .orange))
            tabs.open(calendar)
            #expect(tabs.tabs.count == 1 && tabs.tabs.first?.icon != nil)
            tabs.setIcon(calendar.id, nil)
            #expect(WorkspaceTabs(defaults: defaults).tabs.first?.icon == nil)
        }
    }

    /// Tabs saved by the version before icons come back.
    @Test func tabsSavedBeforeIconsAreRead() throws {
        try withTabs { tabs, defaults in
            tabs.open(doc("a.md"))
            let data = try #require(defaults.data(forKey: "workspace.tabs"))
            #expect(!String(decoding: data, as: UTF8.self).contains("icon"))
            #expect(WorkspaceTabs(defaults: defaults).tabs.count == 1)
        }
    }

    /// Review finding (2026-12-18): one tab of a kind an app does not know dropped every tab.
    @Test func aTabOfAnUnknownKindLeavesTheOthers() throws {
        try withTabs { tabs, defaults in
            tabs.open(doc("a.md"))
            tabs.open(.place("calendar"))
            let data = try #require(defaults.data(forKey: "workspace.tabs"))
            let text = String(decoding: data, as: UTF8.self).replacingOccurrences(of: "\"place\"", with: "\"hologram\"")
            #expect(text.contains("hologram"))
            defaults.set(Data(text.utf8), forKey: "workspace.tabs")
            let read = WorkspaceTabs(defaults: defaults)
            #expect(read.tabs.map(\.content) == [doc("a.md")] && read.selected == nil)
        }
    }
}
