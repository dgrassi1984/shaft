import Foundation
import Testing
@testable import SHAFTKit

/// Autosave with the instance writing the same document: nothing the operator typed is dropped, and the instance's
/// changes reach the editor only while the operator is not typing.
@MainActor
struct DocumentAutosaverTests {
    /// A server holding one document. Its merge is the shape the real one gives when the changes do not overlap:
    /// whatever the instance appended since `base` stays after the operator's text.
    final class Server {
        var text: String
        var sha: Int = 0
        var sent: [(text: String, base: String)] = []
        var instanceTail = ""
        var ids: [String] = []
        /// The next save is written, and its answer lost on the way.
        var losesAnswer = false
        /// The next save does not reach it.
        var losesRequest = false
        /// Each save's id, and whether it is in: one asked about before it came never goes in.
        var written: [String: Bool] = [:]
        var fail: APIError?

        init(_ text: String) { self.text = text }

        func instanceWrites(_ tail: String) {
            instanceTail += tail
            text += tail
            sha += 1
        }

        func save(_ mine: String, _ base: String, _ id: String) throws -> DocAutosaveResponse {
            sent.append((mine, base))
            ids.append(id)
            if let fail { throw fail }
            if losesRequest { losesRequest = false; throw URLError(.networkConnectionLost) }
            if mine == base {
                if !id.isEmpty, written[id] == nil { written[id] = false }
                if losesAnswer { losesAnswer = false; throw URLError(.networkConnectionLost) }
                return DocAutosaveResponse(path: "a.md", sha: "s\(sha)", text: text, known: written[id])
            }
            if written[id] != nil { return DocAutosaveResponse(path: "a.md", sha: "s\(sha)", text: text) }
            written[id] = true
            let merged = text == base ? mine : (mine.hasSuffix(instanceTail) ? mine : mine + instanceTail)
            if merged != text { text = merged; sha += 1 }
            if losesAnswer { losesAnswer = false; throw URLError(.networkConnectionLost) }
            return DocAutosaveResponse(path: "a.md", sha: "s\(sha)", text: merged)
        }
    }

    private func saver(_ server: Server, editor: Editor) -> DocumentAutosaver {
        let saver = DocumentAutosaver(text: server.text, sha: "s0", retryDelay: .milliseconds(10)) { mine, base, id in
            try server.save(mine, base, id)
        }
        saver.apply = { text, read in
            if let typed = editor.typedBeforeSwap { editor.text = typed; editor.typedBeforeSwap = nil }
            await editor.duringSwap?()
            guard editor.text == read, !editor.composing else { return false }
            editor.text = text
            editor.applied.append(text)
            if let typed = editor.typedAfterSwap { editor.text += typed; editor.typedAfterSwap = nil }
            return true
        }
        saver.current = { editor.text }
        return saver
    }

    final class Editor {
        var text: String
        var applied: [String] = []
        /// What the operator makes of the text after it was read, before a newer version is put in; what they add right after.
        var typedBeforeSwap: String?
        var typedAfterSwap: String?
        var duringSwap: (@MainActor () async -> Void)?
        var composing = false
        init(_ text: String) { self.text = text }
    }

    @Test func savesWithoutAStep() async {
        let server = Server("one\n")
        let editor = Editor("one\n")
        let autosaver = saver(server, editor: editor)
        editor.text = "one\ntwo\n"
        autosaver.edited(editor.text)
        await autosaver.flush()
        #expect(server.text == "one\ntwo\n")
        #expect(autosaver.status == .saved(merged: false))
        #expect(!autosaver.hasUnsaved)
        #expect(autosaver.base == "one\ntwo\n")
        #expect(editor.applied.isEmpty)
    }

    @Test func instanceChangesReachAnIdleEditor() async {
        let server = Server("one\n")
        let editor = Editor("one\n")
        let autosaver = saver(server, editor: editor)
        server.instanceWrites("instance\n")
        editor.text = "ONE\n"
        autosaver.edited(editor.text)
        await autosaver.flush()
        #expect(server.text == "ONE\ninstance\n")
        #expect(editor.text == "ONE\ninstance\n")                 // shown: the operator had not typed since
        #expect(autosaver.base == "ONE\ninstance\n")
        #expect(autosaver.status == .saved(merged: true))
    }

    /// The bug this replaces: saving over the instance's change (or not saving) lost one side's edit.
    @Test func typingDuringASaveIsNeverOverwritten() async {
        let server = Server("one\n")
        let editor = Editor("one\n")
        let autosaver = saver(server, editor: editor)
        server.instanceWrites("instance\n")
        editor.text = "ONE\n"
        editor.typedBeforeSwap = "ONE more\n"                      // while the first save is on its way
        autosaver.edited("ONE\n")
        await autosaver.flush()
        #expect(server.sent.first?.text == "ONE\n")
        #expect(server.sent.first?.base == "one\n")
        #expect(server.sent.count >= 2)
        #expect(server.sent[1].text == "ONE more\n")
        #expect(server.sent[1].base == "ONE\n")                   // made from the text sent, not the merged one
        #expect(server.text == "ONE more\ninstance\n")            // both sides kept
        #expect(editor.text == "ONE more\ninstance\n")
    }

    @Test func remoteVersionShownWhenNothingIsUnsaved() async {
        let server = Server("one\n")
        let editor = Editor("one\n")
        let autosaver = saver(server, editor: editor)
        await autosaver.remote(text: "one\n", sha: "s0")             // already known: nothing
        #expect(editor.applied.isEmpty)
        server.instanceWrites("instance\n")
        await autosaver.remote(text: server.text, sha: "s1")
        #expect(editor.text == "one\ninstance\n")
        #expect(autosaver.sha == "s1")
        #expect(autosaver.base == "one\ninstance\n")
    }

    @Test func remoteVersionWithUnsavedTextIsMerged() async {
        let server = Server("one\n")
        let editor = Editor("one\n")
        let autosaver = saver(server, editor: editor)
        editor.text = "ONE\n"                                       // typed, snapshot not handed over yet
        server.instanceWrites("instance\n")
        await autosaver.remote(text: server.text, sha: "s1")
        await autosaver.flush()
        #expect(server.text == "ONE\ninstance\n")
        #expect(editor.text == "ONE\ninstance\n")
    }

    /// The bug: the editor's text was read, and what was typed before the newer version was in went with the old page.
    @Test func typingAsARemoteVersionIsPutInIsMerged() async {
        let server = Server("one\n")
        let editor = Editor("one\n")
        let autosaver = saver(server, editor: editor)
        server.instanceWrites("instance\n")
        editor.typedBeforeSwap = "ONE\n"
        await autosaver.remote(text: server.text, sha: "s1")
        #expect(server.sent.map(\.text) == ["ONE\n"])
        #expect(server.sent.map(\.base) == ["one\n"])             // not the version it was never made from
        #expect(server.text == "ONE\ninstance\n")
        #expect(editor.text == "ONE\ninstance\n")
        #expect(!autosaver.hasUnsaved)
    }

    @Test func typingRightAfterAVersionIsPutInIsMadeFromIt() async {
        let server = Server("one\n")
        let editor = Editor("one\n")
        let autosaver = saver(server, editor: editor)
        server.instanceWrites("instance\n")
        editor.typedAfterSwap = "more\n"
        await autosaver.remote(text: server.text, sha: "s1")
        #expect(server.sent.map(\.base) == ["one\ninstance\n"])
        #expect(server.text == "one\ninstance\nmore\n")
        #expect(editor.text == server.text)
    }

    @Test func aVersionThatComesWhileAnotherIsPutInIsShownToo() async {
        let server = Server("one\n")
        let editor = Editor("one\n")
        let autosaver = saver(server, editor: editor)
        server.instanceWrites("two\n")
        let first = server.text
        editor.duringSwap = {
            editor.duringSwap = nil
            server.instanceWrites("three\n")
            await autosaver.remote(text: server.text, sha: "s2")
        }
        await autosaver.remote(text: first, sha: "s1")
        #expect(editor.applied == ["one\ntwo\n", "one\ntwo\nthree\n"])
        #expect(autosaver.sha == "s2" && autosaver.base == editor.text)
        #expect(server.sent.isEmpty)
    }

    /// A letter being composed: the version waits, without saving over and over, and the next change brings it in.
    @Test func aRefusedVersionWaitsForTheNextChange() async {
        let server = Server("one\n")
        let editor = Editor("one\n")
        let autosaver = saver(server, editor: editor)
        server.instanceWrites("instance\n")
        editor.composing = true
        await autosaver.remote(text: server.text, sha: "s1")
        #expect(server.sent.count == 1)
        #expect(editor.text == "one\n" && autosaver.base == "one\n")
        editor.composing = false
        editor.text = "one è\n"
        autosaver.edited(editor.text)
        await autosaver.flush()
        #expect(server.text == "one è\ninstance\n")               // the instance's line is not taken back out
        #expect(editor.text == server.text)
    }

    /// The bug: both had written the same (an accent being composed kept the instance's out), the operator then deleted it,
    /// and it came back: the saver still told the change from the text before.
    @Test func whatBothWroteCanBeDeletedAgain() async {
        for polled in [false, true] {
            let server = Server("caf"), editor = Editor("caf")
            let saver = saver(server, editor: editor)
            editor.composing = true
            server.text = "caf\u{e9}"
            server.sha = 1
            await saver.remote(text: server.text, sha: "s1")
            #expect(editor.text == "caf")
            editor.composing = false
            editor.text = "caf\u{e9}"
            if !polled { saver.edited(editor.text) }            // else the next look finds the two the same
            await saver.flush()
            #expect(saver.base == "caf\u{e9}")
            editor.text = "caf"
            saver.edited(editor.text)
            await saver.flush()
            #expect(server.text == "caf" && editor.text == "caf")
        }
    }

    /// The bug: written and deleted again before it was handed over (the typing never stopped), it came back.
    @Test func whatBothWroteIsNoticedAsItIsTyped() async {
        let server = Server("caf"), editor = Editor("caf")
        let saver = saver(server, editor: editor)
        editor.composing = true
        server.text = "caf\u{e9}"
        server.sha = 1
        await saver.remote(text: server.text, sha: "s1")
        editor.composing = false
        for text in ["caf\u{e9}", "caf"] {
            editor.text = text
            saver.typing(text)
        }
        saver.edited(editor.text)
        await saver.flush()
        #expect(server.text == "caf" && editor.text == "caf")
    }

    /// The bug: an accent the editor writes another way than the server passed for a change of the operator's.
    @Test func anAccentWrittenAnotherWayIsNoChange() async {
        for noticed in [false, true] {
            let server = Server("cafe\n"), editor = Editor("cafe\n")
            let saver = saver(server, editor: editor)
            editor.composing = true
            server.text = "caf\u{e9}\n"
            server.sha = 1
            await saver.remote(text: server.text, sha: "s1")
            editor.composing = false
            editor.text = "cafe\u{301}\n"
            if noticed { saver.typing(editor.text) } else { saver.edited(editor.text) }
            #expect(Array(saver.base.utf16) == Array(editor.text.utf16))
        }
    }

    /// The editor cannot give its text (a change it cannot save in place): it is not replaced, and nothing is sent.
    @Test func textThatCannotBeReadIsNotReplaced() async {
        let server = Server("one\n")
        let editor = Editor("one\n")
        let autosaver = saver(server, editor: editor)
        server.instanceWrites("instance\n")
        editor.text = "typed\n"
        autosaver.current = { nil }
        await autosaver.remote(text: server.text, sha: "s1")
        #expect(editor.text == "typed\n" && autosaver.base == "one\n")
        #expect(server.sent.isEmpty)
    }

    /// The editor handed over newer text, then holds a change it cannot give: what it gave is still saved.
    @Test func textHandedOverIsSavedThoughTheEditorCanNoLongerBeRead() async {
        let server = Server("one\n")
        let editor = Editor("one\n")
        let autosaver = saver(server, editor: editor)
        server.instanceWrites("instance\n")
        editor.duringSwap = {
            editor.duringSwap = nil
            autosaver.edited("ONE more\n")
            editor.text = "unreadable"
            autosaver.current = { nil }
        }
        editor.text = "ONE\n"
        autosaver.edited(editor.text)
        while autosaver.hasUnsaved { await Task.yield() }
        #expect(server.sent.map(\.text) == ["ONE\n", "ONE more\n"])
        #expect(server.text == "ONE more\ninstance\n")
        #expect(editor.text == "unreadable")
    }

    /// Refused while a letter was being composed: put in as Edit is left, and never taken back out of the document.
    @Test func whatTheEditorRefusedIsPutInWhenAskedAgain() async {
        let server = Server("one\n")
        let editor = Editor("one\n")
        let autosaver = saver(server, editor: editor)
        server.instanceWrites("instance\n")
        let swap = autosaver.apply
        autosaver.apply = { _, _ in false }
        editor.text = "ONE\n"
        autosaver.edited(editor.text)
        await autosaver.flush()
        #expect(editor.text == "ONE\n")
        autosaver.apply = swap
        await autosaver.catchUp()
        #expect(editor.text == "ONE\ninstance\n")
        await autosaver.flush()
        #expect(server.text == "ONE\ninstance\n")
        #expect(autosaver.base == autosaver.saved)
        #expect(server.sent.count == 1)
    }

    /// The bug: a version the instance wrote as a save ended was ignored for good, and suggestions were then told from the
    /// text without it.
    @Test func aVersionThatComesDuringASaveIsAskedForAgain() async {
        let server = Server("one\n")
        let editor = Editor("one\n")
        var autosaver: DocumentAutosaver!
        autosaver = DocumentAutosaver(text: "one\n", sha: "s0", retryDelay: .milliseconds(10)) { mine, base, id in
            let answer = try server.save(mine, base, id)
            if server.sent.count == 1 {                            // written, and read by a poll, before our answer is in
                server.instanceWrites("instance\n")
                await autosaver.remote(text: server.text, sha: "s\(server.sha)")
            }
            return answer
        }
        autosaver.apply = { text, read in
            guard editor.text == read else { return false }
            editor.text = text
            return true
        }
        autosaver.current = { editor.text }
        editor.text = "ONE\n"
        autosaver.edited(editor.text)
        await autosaver.flush()
        #expect(server.text == "ONE\ninstance\n")
        #expect(editor.text == server.text && autosaver.base == server.text)
        #expect(autosaver.knows("s2") && !autosaver.busy)
        #expect(server.sent.count == 2)
    }

    /// A version read before our save went in, and told after: the older text never takes the place of the newer.
    @Test func anOlderVersionToldDuringASaveIsNotShown() async {
        let server = Server("one\n")
        let editor = Editor("one\n")
        server.instanceWrites("instance\n")
        let older = server.text
        var autosaver: DocumentAutosaver!
        autosaver = DocumentAutosaver(text: "one\n", sha: "s0", retryDelay: .milliseconds(10)) { mine, base, id in
            let answer = try server.save(mine, base, id)
            await autosaver.remote(text: older, sha: "s1")
            return answer
        }
        autosaver.apply = { text, read in
            guard editor.text == read else { return false }
            editor.text = text
            editor.applied.append(text)
            return true
        }
        autosaver.current = { editor.text }
        editor.text = "ONE\n"
        autosaver.edited(editor.text)
        await autosaver.flush()
        #expect(!editor.applied.contains(older))
        #expect(editor.text == "ONE\ninstance\n" && server.text == editor.text)
        #expect(autosaver.knows("s1"))
    }

    /// The bug: a save was written and its answer lost; what was typed since then went out as made from the old base, and
    /// the merge put the same words in twice. The server is asked about that save first.
    @Test func whatIsTypedAfterALostAnswerIsToldFromTheSaveThatIsIn() async {
        let server = Server("one\n")
        let editor = Editor("one\n")
        let autosaver = saver(server, editor: editor)
        server.losesAnswer = true
        editor.text = "one a\n"
        autosaver.edited(editor.text)
        while server.sent.isEmpty { await Task.yield() }
        editor.text = "one ab\n"
        autosaver.edited(editor.text)
        await autosaver.flush()
        #expect(server.sent.map(\.text) == ["one a\n", "one\n", "one ab\n"])
        #expect(server.sent.map(\.base) == ["one\n", "one\n", "one a\n"])
        #expect(server.ids[0] == server.ids[1] && server.ids[1] != server.ids[2])
        #expect(server.text == "one ab\n" && !autosaver.hasUnsaved)
    }

    @Test func aSaveWithNoAnswerIsSentAgainAsItWas() async {
        let server = Server("one\n")
        let editor = Editor("one\n")
        let autosaver = saver(server, editor: editor)
        server.losesAnswer = true
        editor.text = "one a\n"
        autosaver.edited(editor.text)
        await autosaver.flush()
        #expect(server.sent.map(\.text) == ["one a\n", "one a\n"] && server.ids[0] == server.ids[1])
        #expect(!autosaver.hasUnsaved)
    }

    /// The bug: a change undone while offline was sent all the same, over what the instance had written there.
    @Test func aChangeUndoneBeforeItsSaveArrivedIsNotSent() async {
        let server = Server("red\n")
        let editor = Editor("red\n")
        let autosaver = saver(server, editor: editor)
        server.losesRequest = true
        editor.text = "blue\n"
        autosaver.edited(editor.text)
        while server.sent.isEmpty { await Task.yield() }
        editor.text = "red\n"
        autosaver.edited(editor.text)
        server.text = "green\n"
        server.sha = 1
        await autosaver.flush()
        #expect(server.text == "green\n" && editor.text == "green\n")
        #expect(server.sent.map(\.text) == ["blue\n", "red\n", "red\n"])
        #expect(!autosaver.hasUnsaved && autosaver.base == "green\n")
    }

    /// The bug: asked about, its answer lost, and typed again: sent with the id that no longer goes in, it was lost.
    @Test func aChangeTypedAgainAfterItWasAskedAboutIsSaved() async {
        let server = Server("red\n")
        let editor = Editor("red\n")
        let autosaver = saver(server, editor: editor)
        server.losesRequest = true
        editor.text = "blue\n"
        autosaver.edited(editor.text)
        while server.sent.isEmpty { await Task.yield() }
        editor.text = "red\n"
        autosaver.edited(editor.text)
        server.losesAnswer = true
        while server.sent.count < 2 { await Task.yield() }
        editor.text = "blue\n"
        autosaver.edited(editor.text)
        await autosaver.flush()
        #expect(server.text == "blue\n" && editor.text == "blue\n" && !autosaver.hasUnsaved)
    }

    /// The bug: the question refused, the save it was about was forgotten, and its words went in twice.
    @Test func aSaveWhoseQuestionIsRefusedIsAskedAboutAgain() async {
        let server = Server("one\n")
        let editor = Editor("one\n")
        let autosaver = saver(server, editor: editor)
        server.losesAnswer = true
        editor.text = "one a\n"
        autosaver.edited(editor.text)
        while server.sent.isEmpty { await Task.yield() }
        editor.text = "one\n"                                       // undone: nothing looks unsaved
        autosaver.edited(editor.text)
        server.fail = .server(status: 409, error: ServerError(code: "refused", message: "gone"))
        await autosaver.flush()
        #expect(server.text == "one a\n" && autosaver.hasUnsaved)      // not to be closed as if all were in
        server.fail = nil
        await autosaver.flush()
        #expect(server.text == "one\n" && server.sent.last?.base == "one a\n")
    }

    /// The bug: a poll told of that very save, and it was shown over the undo.
    @Test func aPollOfASaveWithNoAnswerDoesNotUndoTheUndo() async {
        let server = Server("one\n")
        let editor = Editor("one\n")
        let autosaver = saver(server, editor: editor)
        server.losesAnswer = true
        editor.text = "one a\n"
        autosaver.edited(editor.text)
        while server.sent.isEmpty { await Task.yield() }
        editor.text = "one\n"
        autosaver.edited(editor.text)
        server.fail = .server(status: 409, error: ServerError(code: "refused", message: "no"))
        await autosaver.flush()
        server.fail = nil
        await autosaver.remote(text: "one a\n", sha: "s1")
        await autosaver.flush()
        #expect(editor.text == "one\n" && server.text == "one\n" && !autosaver.hasUnsaved)
    }

    /// The bug: the same save, refused when sent again, was sent again for ever, and whether it was in never asked.
    @Test func aSaveRefusedWhenSentAgainIsAskedAbout() async {
        let server = Server("one\n")
        let editor = Editor("one\n")
        var autosaver: DocumentAutosaver!
        var tries = 0
        autosaver = DocumentAutosaver(text: "one\n", sha: "s0", retryDelay: .milliseconds(10)) { mine, base, id in
            tries += mine == "one a\n" ? 1 : 0
            if mine == "one a\n", tries == 2 {
                throw APIError.server(status: 409, error: ServerError(code: "refused", message: "no"))
            }
            return try server.save(mine, base, id)
        }
        autosaver.current = { editor.text }
        server.losesAnswer = true
        editor.text = "one a\n"
        autosaver.edited(editor.text)
        await autosaver.flush()
        #expect(tries == 2 && server.sent.map(\.text) == ["one a\n", "one\n"])
        #expect(server.text == "one a\n" && !autosaver.hasUnsaved)
    }

    /// The bug: a text refused by the server kept the shorter one typed since from being sent.
    @Test func whatIsTypedAfterARefusedTextIsSent() async {
        let server = Server("one\n")
        let editor = Editor("one\n")
        var autosaver: DocumentAutosaver!
        autosaver = DocumentAutosaver(text: "one\n", sha: "s0", retryDelay: .milliseconds(10)) { mine, base, id in
            guard mine != "too long\n" else {
                editor.text = "short\n"
                autosaver.edited(editor.text)
                throw APIError.server(status: 409, error: ServerError(code: "refused", message: "too large"))
            }
            return try server.save(mine, base, id)
        }
        autosaver.current = { editor.text }
        editor.text = "too long\n"
        autosaver.edited(editor.text)
        await autosaver.flush()
        #expect(server.text == "short\n" && !autosaver.hasUnsaved)
    }

    /// The bug: a version told while there was something unsaved counted as taken in before any save had brought it, and
    /// the change undone meanwhile left it out for good.
    @Test func aVersionIsTakenInThoughTheChangeIsUndone() async {
        let server = Server("one\n")
        let editor = Editor("one\n")
        let autosaver = saver(server, editor: editor)
        server.instanceWrites("instance\n")
        server.fail = .server(status: 409, error: ServerError(code: "refused", message: "no"))
        editor.text = "ONE\n"
        await autosaver.remote(text: server.text, sha: "s1")
        while autosaver.busy { await Task.yield() }
        #expect(!autosaver.knows("s1"))
        server.fail = nil
        editor.text = "one\n"
        autosaver.edited(editor.text)
        await autosaver.remote(text: server.text, sha: "s1")
        await autosaver.flush()
        #expect(editor.text == "one\ninstance\n" && autosaver.knows("s1"))
    }

    /// The bug: the instance put an earlier text back, whose sha the editor had seen, and it was ignored as an old read.
    @Test func anEarlierTextPutBackIsShown() async {
        let server = Server("one\n")
        let editor = Editor("one\n")
        let autosaver = saver(server, editor: editor)
        editor.text = "two\n"
        autosaver.edited(editor.text)
        await autosaver.flush()
        await autosaver.remote(text: "two\n", sha: "s1")
        server.text = "one\n"
        server.sha = 0
        await autosaver.remote(text: "one\n", sha: "s0")
        await autosaver.flush()
        #expect(editor.text == "one\n" && autosaver.base == "one\n")
        #expect(server.text == "one\n")
    }

    @Test func nothingIsSentOnceDropped() async {
        let server = Server("one\n")
        let editor = Editor("one\n")
        let autosaver = saver(server, editor: editor)
        editor.text = "dropped\n"
        autosaver.edited(editor.text)
        autosaver.drop()
        autosaver.edited("later\n")
        await autosaver.flush()
        #expect(!autosaver.hasUnsaved)
        #expect(server.text == "one\n")
    }

    @Test func anOlderReadOfOurOwnSaveChangesNothing() async {
        let server = Server("one\n")
        let editor = Editor("one\n")
        let autosaver = saver(server, editor: editor)
        editor.text = "two\n"
        autosaver.edited(editor.text)
        await autosaver.flush()
        await autosaver.remote(text: "one\n", sha: "s0")             // a poll that read before the save
        await autosaver.remote(text: "two\n", sha: autosaver.sha)
        #expect(editor.text == "two\n")
        #expect(editor.applied.isEmpty)
    }

    @Test func aRefusalWaitsForTheNextChange() async {
        let server = Server("one\n")
        server.fail = .server(status: 409, error: ServerError(code: "refused", message: "gone"))
        let editor = Editor("one\n")
        let autosaver = saver(server, editor: editor)
        editor.text = "two\n"
        autosaver.edited(editor.text)
        await autosaver.flush()
        #expect(autosaver.status == .failed("gone"))
        #expect(server.sent.count == 1)
        #expect(autosaver.hasUnsaved)
        server.fail = nil
        autosaver.edited("two\n")
        await autosaver.flush()
        #expect(server.text == "two\n")
        #expect(!autosaver.hasUnsaved)
    }

    @Test func autosaveAnswerDecodesWithoutOptionalFields() throws {
        let json = #"{"said":"saved","path":"a.md","sha":"x","text":"t"}"#
        let answer = try SHAFTJSON.decoder().decode(DocAutosaveResponse.self, from: Data(json.utf8))
        #expect(answer.conflicts == 0)
        #expect(answer.dropped.isEmpty)
    }
}
