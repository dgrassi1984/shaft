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
        var fail: APIError?

        init(_ text: String) { self.text = text }

        func instanceWrites(_ tail: String) {
            instanceTail += tail
            text += tail
            sha += 1
        }

        func save(_ mine: String, _ base: String) throws -> DocAutosaveResponse {
            sent.append((mine, base))
            if let fail { throw fail }
            let merged = text == base ? mine : (mine.hasSuffix(instanceTail) ? mine : mine + instanceTail)
            if merged != text { text = merged; sha += 1 }
            return DocAutosaveResponse(path: "a.md", sha: "s\(sha)", text: merged)
        }
    }

    private func saver(_ server: Server, editor: Editor) -> DocumentAutosaver {
        let saver = DocumentAutosaver(text: server.text, sha: "s0", retryDelay: .milliseconds(10)) { mine, base in
            try server.save(mine, base)
        }
        saver.apply = { editor.text = $0; editor.applied.append($0) }
        saver.current = { editor.text }
        return saver
    }

    final class Editor {
        var text: String
        var applied: [String] = []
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
        autosaver.current = {
            // The operator keeps typing while the first save is on its way.
            if server.sent.count == 1, editor.text == "ONE\n" { editor.text = "ONE more\n" }
            return editor.text
        }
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
