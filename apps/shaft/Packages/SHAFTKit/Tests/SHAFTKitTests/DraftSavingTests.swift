import Foundation
import Testing
@testable import SHAFTKit

@MainActor
struct DraftSavingTests {
    @Test func switchingConversationsKeepsTheDraftWithItsOriginalChat() throws {
        let folder = try temporaryFolder("draft-switch")
        defer { try? FileManager.default.removeItem(at: folder) }
        let store = try makeStore(folder)
        let first = store.chat("example", .thread("web-a"))
        let second = store.chat("example", .thread("web-b"))
        first.draft.text = "First chat"
        #expect(try store.drafts.load("example", cid: "web-a").isEmpty)

        first.stop()
        #expect(second.draft.isEmpty)
        #expect(try store.drafts.load("example", cid: "web-a").text == "First chat")
        #expect(try store.drafts.load("example", cid: "web-b").isEmpty)
    }

    @Test func voiceAppendAndClearCannotBeOverwrittenByPendingTyping() async throws {
        let folder = try temporaryFolder("draft-voice")
        defer { try? FileManager.default.removeItem(at: folder) }
        let store = try makeStore(folder)
        let chat = store.chat("example", .from)
        chat.draft.text = "Typed"
        try store.appendVoiceDraft("Spoken", instance: "example", cid: "from")
        #expect(try store.drafts.load("example", cid: "from").text == "Typed\n\nSpoken")

        chat.draft.text += " with edits"
        chat.draft = Draft()
        #expect(try store.drafts.load("example", cid: "from").isEmpty)
        try await Task.sleep(for: .milliseconds(650))
        #expect(try store.drafts.load("example", cid: "from").isEmpty)
    }

    @Test func continuousTypingReachesDiskBeforeTheComposerGoesQuiet() async throws {
        let folder = try temporaryFolder("draft-typing")
        defer { try? FileManager.default.removeItem(at: folder) }
        let store = try makeStore(folder)
        let chat = store.chat("example", .from)
        let start = ContinuousClock.now
        let newEdit = start + .milliseconds(1_750)
        #expect(ChatStore.draftSaveDeadline(firstEdit: start, lastEdit: start) == start + .milliseconds(500))
        #expect(ChatStore.draftSaveDeadline(firstEdit: start, lastEdit: newEdit) == start + .seconds(2))
        for edit in 0..<10 {
            chat.draft.text = "Typing \(edit)"
            try await Task.sleep(for: .milliseconds(225))
        }
        #expect(!(try store.drafts.load("example", cid: "from")).isEmpty)
        try await waitUntil(timeout: .seconds(2)) {
            (try? store.drafts.load("example", cid: "from").text) == "Typing 9"
        }
    }

    @Test func releasingTheOwnerFlushesAnEditEvenWhenTheChatIsStillHeld() throws {
        let folder = try temporaryFolder("draft-owner")
        defer { try? FileManager.default.removeItem(at: folder) }
        var store: InstancesStore? = try makeStore(folder)
        weak var owner = store
        let chat = try #require(store?.chat("example", .from))
        let drafts = try #require(store?.drafts)
        chat.draft.text = "Save on release"
        #expect(try drafts.load("example", cid: "from").isEmpty)
        store = nil
        #expect(owner == nil)
        #expect(try drafts.load("example", cid: "from").text == "Save on release")
        #expect(chat.draft.text == "Save on release")
    }

    private func makeStore(_ folder: URL) throws -> InstancesStore {
        try NavigationTests().makeStore(StubServer { _ in throw StubServer.NetworkDown() }, folder: folder)
    }
}
